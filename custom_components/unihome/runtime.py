"""Per-config-entry runtime: owns the stack, fans bus pushes out to entities and the panel."""
from __future__ import annotations

import asyncio
import collections
import contextlib
import copy
import gc
import inspect
import logging
import math
import random
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send

if TYPE_CHECKING:
    from unihome.ble.router_ssh_proxy import RouterBleProxyManager

from . import _util
from .core import badge as bdg
from .core import display as disp
from .core import filters as flt
from .core import stack_adapter as sa
from .const import DOMAIN, LOG_BUFFER, MESH_GATEWAY_MODEL_TOKENS, PANEL_URL_PATH, PUSH_COALESCE_S, fast_copy, hidden_tabs_from_options, merged_options
from .entity import EntityManager, UniHomeEntity
from .core.latency_store import async_load_seeds, async_save_seeds
from .core.redact import scrub
from .core.supervisor import ISSUE_LOGIN, Supervisor

HISTORY = 60                 # latency samples kept per path (panel sparkline)
SAMPLE_S = 10.0              # how often a latency sample is taken while the panel is open
HEAVY_PROP_TTL_S = 300.0     # min refresh interval (s) for cached heavy router/diagnostic props
FAST_OCCUPANCY_POLL_S = 5.0  # fast sync cadence (s) for unpushed mains-powered occupancy sensors
_MAINS_OCCUPANCY_MODELS = frozenset({
    "linp.sensor_occupy.hb01",
    "linp.sensor_occupy.es4b",
    "yeelink.sensor_occupy.a",
    "ainice.sensor_occupy.rd",
    "izq.sensor_occupy.24",
    "izq.sensor_occupy.24n",
    "090615.sensor_occupy.mw",
    "090615.sensor_occupy.xw",
    "rhj.sensor_occupy.l730a",
    "lumi.motion.ac01",
    "lumi.sensor_occupy.agl1",
    "lumi.sensor_occupy.acn01",
})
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
_APPLIANCE_PREFIXES = ("homeconnect:", "haier:")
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
_BRAND_TRANSPORT_PREFIXES = frozenset({
    "haier",
    "zhonghong",
    "aqara",
    "gree",
    "midea",
    "daikin",
    "broadlink",
    "tuya",
    "homeconnect",
    "tplink",
    "shelly",
    "yeelight",
    "wiz",
    "hue",
})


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


def _infer_device_category(model: str, urn: str, ent_rows: Sequence[Mapping[str, Any]]) -> str:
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
        self.records: collections.deque[dict[str, Any]] = collections.deque(maxlen=size)
        self.listeners: list[Callable[[dict[str, Any]], None]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = scrub(record.getMessage())
        except Exception:
            msg = "(unformattable log record)"
        row = {"ts": record.created, "level": record.levelname.upper(), "logger": record.name, "msg": msg[:500]}
        self.records.append(row)
        if self.listeners:
            for cb in tuple(self.listeners):
                with contextlib.suppress(Exception):
                    cb(row)


def _trim_all_caches(loader: Any) -> None:
    """Release transient spec/miio2miot/derived customizes caches.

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
    if did.startswith("blt."):
        return True
    if info is None:
        dev_fn = getattr(hub, "device", None)
        info = dev_fn(did) if callable(dev_fn) else None
    spec_fn = getattr(hub, "spec_for", None)
    spec = spec_fn(did) if callable(spec_fn) else None
    from .core.supervisor import is_sleepy_or_passive_device as _sup_sleepy

    return _sup_sleepy(info, spec)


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


class UniHomeRuntime:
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
        self._refresh_failed_at: dict[str, float] = {}
        self._heavy_read_at: dict[tuple[str, int, int], float] = {}
        self._seeds_loaded = False
        self._seed_load_task: asyncio.Task | None = None
        self.pending_region: str | None = None    # region of a running cloud login
        self.reload_scheduled = False
        self._poll_task: asyncio.Task | None = None
        self._poll_interval: int = 0
        self._poll_backoff: dict[str, tuple[int, float]] = {}
        self._fast_occ_backoff: dict[str, tuple[int, float]] = {}
        self.manager = EntityManager(self)
        self._scene_adder: Callable[[list[Any]], None] | None = None
        self._scene_entities: dict[str, Any] = {}
        self.logs = LogBuffer()
        self.excluded: set[str] = set()          # dids dropped by the import filters
        self.started = time.time()
        self._listeners: dict[str, tuple[DeviceCb, ...]] = {}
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
        self._cloud_stats: dict[str, dict[str, Any]] = {}
        self._cloud_stat_specs: dict[str, tuple[str, str, float]] = {}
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
        self._video: Any = _VIDEO_UNSET
        self._post_trim_handle: asyncio.TimerHandle | None = None
        from .core.light_groups import LightGroupManager

        self.light_groups = LightGroupManager(hass, entry, self)
        from unihome.core.customizes.store import set_user_customizes

        set_user_customizes(self.option("customizes") or {})
        from .core.device_notices import DeviceNotices

        self.notices = DeviceNotices(self)        # device added / removed notices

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
        return mgr

    @video.setter
    def video(self, value: Any) -> None:
        self._video = value

    @property
    def attached_video(self) -> Any:
        mgr = getattr(self, "_video", _VIDEO_UNSET)
        return None if mgr is _VIDEO_UNSET else mgr

    def schedule_post_setup_trim(self, delay_s: float = 5.0) -> None:
        """Debounced one-shot trim releasing transient catalog/AST caches after setup."""
        handle = getattr(self, "_post_trim_handle", None)
        if handle is not None:
            handle.cancel()
            self._post_trim_handle = None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def _run_trim() -> None:
            self._post_trim_handle = None
            if getattr(self, "_stopped", False):
                return
            _trim_all_caches(getattr(getattr(self, "stack", None), "spec_loader", None))
            gc.collect()

        self._post_trim_handle = loop.call_later(max(0.1, float(delay_s)), _run_trim)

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

    @property
    def options(self) -> dict[str, Any]:
        raw = self.entry.options
        if self._opt_merged is None or self._opt_raw is None or raw != self._opt_raw:
            self._opt_src = raw
            self._opt_raw = fast_copy(dict(raw))
            self._opt_merged = merged_options(self._opt_raw)
        return fast_copy(self._opt_merged)

    # ``merged_options`` copies defaults; ``option()`` caches one merged view and
    # avoids full-dict equality when the underlying options mapping object hasn't changed,
    # checking only the requested key for in-place edits and returning fast copies.
    _opt_src: Any = None
    _opt_raw: dict[str, Any] | None = None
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

    def option(self, key: str, default: Any = None) -> Any:
        """``self.options.get(key, default)`` from the cached merged view. Containers come back
        as copies, so a caller can never change the cache."""
        raw = self.entry.options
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
        if rebuild:
            self._opt_src = raw
            self._opt_raw = fast_copy(dict(raw))
            self._opt_merged = merged_options(self._opt_raw)
        v = self._opt_merged.get(key, default)
        return fast_copy(v)

    def is_esphome_enabled(self) -> bool:
        """Return True unless built-in ESPHome integration is explicitly disabled."""
        return esphome_enabled(getattr(getattr(self, "entry", None), "options", None))

    # -------------------------------------------------------------- wiring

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
            and (vid_opt.get("sources") or vid_opt.get("lock_cameras") or vid_opt.get("enabled") is True)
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

    def _start_seed_load(self) -> None:
        if getattr(self, "_stopped", False) or getattr(self, "_seeds_loaded", False):
            return
        if getattr(self, "_seed_load_task", None) is not None:
            return
        router = getattr(getattr(self, "stack", None), "router", None)
        if router is None or getattr(self, "hass", None) is None:
            self._seeds_loaded = True
            return
        t = self.hass.async_create_task(self._run_seed_load())
        self._seed_load_task = t
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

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
                except BaseException:
                    return 0
            return 0
        return await self._run_seed_load()

    def _ui_lang(self) -> str:
        return str(getattr(getattr(self.hass, "config", None), "language", "") or "zh")

    def _allow_product_names_io(self) -> bool:
        """Never open ``product_names.json.gz`` synchronously on HA's event loop."""
        from unihome.core.customizes.product_names import is_product_names_cached, load_product_names

        if is_product_names_cached():
            return True
        hass = getattr(self, "hass", None)
        if hass is not None and callable(getattr(hass, "async_add_executor_job", None)):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return True
            task = getattr(self, "_product_names_preload_task", None)
            create_task = getattr(hass, "async_create_task", None)
            if (task is None or task.done()) and not getattr(self, "_stopped", False) and callable(create_task):
                async def _preload() -> None:
                    try:
                        await _util.run_blocking(hass, load_product_names)
                    finally:
                        self._product_names_preload_task = None

                t = create_task(_preload())
                self._product_names_preload_task = t
                tasks = getattr(self, "_tasks", None)
                if isinstance(tasks, set):
                    tasks.add(t)
                    add_done = getattr(t, "add_done_callback", None)
                    if callable(add_done):
                        add_done(tasks.discard)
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
                async_fetch_product_names,
                is_queryable_miot_model,
                load_product_names,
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

            zh_map, _en_map = await _util.run_blocking(self.hass, load_product_names)
            missing = sorted({
                str(d.model).strip()
                for d in self.hub.devices.values()
                if getattr(d, "model", None)
                and is_queryable_miot_model(d.model)
                and str(d.model).strip() not in zh_map
                and str(d.model).strip() not in self._product_names
            })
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

    async def _async_start_esphome(self) -> None:
        if not self.is_esphome_enabled():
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
            nids = self.esphome.node_ids()
            if nids:
                try:
                    from homeassistant.components import zeroconf as ha_zc

                    zc = await ha_zc.async_get_instance(self.hass)
                    self.esphome.set_zeroconf_instance(zc)
                except Exception:
                    pass
            for nid in nids:
                self.esphome_bridge.sync_node_entities(nid, only_domain="update")
            if self.mesh_pool is not None and self._mesh_mgr_detach is None:
                attach = getattr(self.mesh_pool, "attach_esphome_manager", None)
                if callable(attach):
                    self._mesh_mgr_detach = attach(self.esphome)
            if self.esphome.persistent:
                await self.esphome.start_persistent()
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
            pool, mesh_tr = find_mesh_pool_and_transport(self)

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
            if not getattr(pool, "_running", False):
                start_fn = getattr(pool, "start", None)
                if callable(start_fn):
                    try:
                        res = start_fn()
                        if inspect.isawaitable(res):
                            await res
                    except Exception as err:
                        _LOG.debug("ESPHome Mesh pool start skipped: %s", err)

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

    # ------------------------------------------------------------ cloud auth

    @callback
    def _on_auth_error(self, exc: BaseException) -> None:
        """The cloud rejected the saved session: repair issue + HA reauth (QR). Local paths keep going."""
        self.supervisor.issues.raise_issue(ISSUE_LOGIN)
        if self.reauth_started:
            return
        self.reauth_started = True
        start = getattr(self.entry, "async_start_reauth", None)
        if callable(start):
            try:
                start(self.hass)
            except Exception:
                _LOG.exception("could not start the reauth flow")

    def invalidate_ble_cache(self) -> None:
        """Clear cached BLE bindkeys and MiBeacon cipher state after settings/account updates."""
        checked = getattr(self, "_ble_checked_unknown_macs", None)
        if isinstance(checked, dict):
            checked.clear()
        ble = getattr(getattr(self, "stack", None), "ble", None)
        fn = getattr(ble, "forget_cache", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn()

    async def _async_apply_account(self, acct: Any = None) -> bool:
        apply_acc = getattr(getattr(self, "stack", None), "apply_account", None)
        if not callable(apply_acc):
            return False
        cloud_fn = getattr(acct, "cloud", None) if acct is not None else None
        session = cloud_fn() if callable(cloud_fn) else None
        try:
            n_params = len(inspect.signature(apply_acc).parameters)
        except (TypeError, ValueError):
            n_params = 2
        if n_params >= 2 or _util.accepts_kw(apply_acc, "session"):
            await sa.maybe_await(apply_acc(None, session))
        elif n_params >= 1:
            await sa.maybe_await(apply_acc(None))
        else:
            await sa.maybe_await(apply_acc())
        return True

    @callback
    def _on_auth_ok(self) -> None:
        self.reauth_started = False
        self.invalidate_ble_cache()
        self.supervisor.issues.clear(ISSUE_LOGIN)
        if getattr(self, "reload_scheduled", False):
            return
        self._spawn(self.async_cloud_resumed())

    async def async_cloud_resumed(self) -> int:
        """A fresh session is in place: add cloud paths that were missing, refresh the cloud ones."""
        try:
            if not await self._async_apply_account(self.account):
                await sa.maybe_await(self.stack.rescan())
        except Exception as e:
            _LOG.warning("rescan after cloud login failed: %s", type(e).__name__)
        self.supervisor.look_soon()          # subscribe to the health of paths the rescan added
        n = 0
        for _name, t in self._router_transports():
            if sa.kind_str(t.kind) not in ("cloud_http", "cloud_mqtt"):
                continue
            lister = getattr(t, "list_devices", None)
            if sa.kind_str(t.kind) == "cloud_http" and callable(lister):
                try:
                    await lister()
                except Exception as e:
                    _LOG.debug("cloud device list after login failed: %s", type(e).__name__)
            self.supervisor.on_path_back(t)
            n += 1
        await self.async_sync_scenes()
        return n

    def register_scenes(self, add: Callable[[list[Any]], None]) -> None:
        self._scene_adder = add

    async def async_sync_scenes(self) -> int:
        """Create or update HA scene entities from the account snapshot; remove vanished ones."""
        if self._scene_adder is None or self.account is None:
            return 0
        scenes_fn = getattr(self.account, "scenes", None)
        rows = list(scenes_fn()) if callable(scenes_fn) else []
        from .scene import UniHomeScene

        wanted = {str(r["id"]): r for r in rows if r.get("id") and r.get("name")}
        removed = [sid for sid in list(self._scene_entities) if sid not in wanted]
        for sid in removed:
            ent = self._scene_entities.pop(sid)
            rm = getattr(ent, "async_remove", None)
            if callable(rm):
                try:
                    await rm(force_remove=True)
                except Exception:
                    _LOG.debug("scene removal failed for %s", sid)
        to_add: list[Any] = []
        for sid, row in wanted.items():
            if sid in self._scene_entities:
                ent = self._scene_entities[sid]
                ent._attr_name = str(row["name"])
                ent.home_id = str(row.get("home_id") or "")
                continue
            ent = UniHomeScene(self, row)
            self._scene_entities[sid] = ent
            to_add.append(ent)
        if to_add:
            self._scene_adder(to_add)
        return len(self._scene_entities)

    def start_polling(self) -> None:
        """Refresh devices that have no push transport every ``poll_interval`` s (0 = off)."""
        interval = int(self.option("poll_interval") or 0)
        self._poll_interval = interval
        if interval > 0 and self._poll_task is None and not getattr(self, "_stopped", False):
            bg = getattr(self.hass, "async_create_background_task", None)
            if callable(bg):
                self._poll_task = bg(self._poll_loop(interval), name="unihome_poll")
            else:
                loop = getattr(self.hass, "loop", None)
                if loop is not None:
                    self._poll_task = loop.create_task(self._poll_loop(interval))
                else:
                    self._poll_task = asyncio.create_task(self._poll_loop(interval))

    def _restart_polling(self) -> None:
        task, self._poll_task = self._poll_task, None
        if task is not None and not task.done():
            task.cancel()
        if not getattr(self, "_stopped", False):
            self.start_polling()

    async def _poll_loop(self, interval: int) -> None:
        while not getattr(self, "_stopped", False):
            full_wait = interval * random.uniform(0.9, 1.1)
            if interval <= FAST_OCCUPANCY_POLL_S or not self._has_fast_occupancy_targets():
                await asyncio.sleep(full_wait)
            else:
                remaining = full_wait
                while remaining > 0.0 and not getattr(self, "_stopped", False):
                    if not self._has_fast_occupancy_targets():
                        await asyncio.sleep(remaining)
                        break
                    step = min(remaining, FAST_OCCUPANCY_POLL_S * random.uniform(0.9, 1.1))
                    await asyncio.sleep(step)
                    remaining -= step
                    if getattr(self, "_stopped", False):
                        break
                    if remaining > 1.0:
                        await self.async_poll_fast_occupancy_once()
            if getattr(self, "_stopped", False):
                break
            await self.async_poll_once()

    def _poll_transport_context(
        self,
    ) -> tuple[
        list[Any],
        dict[str, list[Any]],
        list[Any],
        list[Any],
        Any,
        Callable[[Any, str], bool],
        Callable[[str, set[str]], bool],
        Callable[[str], bool],
        Callable[[str], bool],
        Callable[[str], bool],
        bool,
    ]:
        wide_push: list[Any] = []
        per_device: dict[str, list[Any]] = {}
        push_only_per_device: list[Any] = []
        local_transports: list[Any] = []
        stack = getattr(self, "stack", None)
        transports = getattr(stack, "transports", ()) if stack is not None else ()
        for t in transports or ():
            kind = sa.kind_str(t.kind)
            if kind in LOCAL_KINDS:
                local_transports.append(t)
            if not getattr(t, "supports_push", False):
                continue
            h = getattr(t, "health", None)
            if h is not None and getattr(h, "connected", True) is False:
                continue
            if callable(getattr(t, "has_push", None)):
                per_device.setdefault(kind, []).append(t)
                if kind == "cloud_mqtt":
                    push_only_per_device.append(t)
            else:
                wide_push.append(t)

        router = getattr(stack, "router", None) if stack is not None else None
        is_push_active = getattr(router, "is_push_active_for", None)

        def _push_active(t: Any, did: str) -> bool:
            is_sb = getattr(t, "is_standby_for", None)
            if callable(is_sb):
                with contextlib.suppress(Exception):
                    if is_sb(did):
                        return False
            if callable(is_push_active):
                with contextlib.suppress(Exception):
                    return bool(is_push_active(t, did))
            return True

        def _wide_push_covers(did: str, srcs: set[str]) -> bool:
            for t in wide_push:
                if not _push_active(t, did):
                    continue
                can_reach = getattr(t, "can_reach", None)
                if callable(can_reach):
                    with contextlib.suppress(Exception):
                        if can_reach(did):
                            return True
                elif sa.kind_str(t.kind) in srcs:
                    return True
            return False

        def _has_active_local_read_reach(did: str) -> bool:
            for t in local_transports:
                is_sb = getattr(t, "is_standby_for", None)
                if callable(is_sb):
                    with contextlib.suppress(Exception):
                        if is_sb(did):
                            continue
                push_only = getattr(t, "is_push_only_read", None)
                if callable(push_only):
                    with contextlib.suppress(Exception):
                        if push_only(did):
                            continue
                with contextlib.suppress(Exception):
                    if t.can_reach(did):
                        return True
            return False

        def _is_push_only_local(did: str) -> bool:
            return not _has_active_local_read_reach(did) and any(
                callable(getattr(t, "is_push_only_read", None))
                and t.is_push_only_read(did)
                and _push_active(t, did)
                and (not callable(getattr(t, "can_reach", None)) or t.can_reach(did))
                for t in (*local_transports, *(t for ts in per_device.values() for t in ts))
            )

        def _has_active_mesh_reader(did: str) -> bool:
            for t in local_transports:
                if not getattr(t, "supports_active_mesh_read", False):
                    continue
                if not _push_active(t, did):
                    continue
                with contextlib.suppress(Exception):
                    if t.can_reach(did):
                        return True
            return False

        poll_only_if_no_local = False
        opt_fn = getattr(self, "option", None)
        if callable(opt_fn):
            try:
                poll_only_if_no_local = bool(opt_fn("poll_only_if_no_local", False))
            except AttributeError:
                poll_only_if_no_local = False

        return (
            wide_push,
            per_device,
            push_only_per_device,
            local_transports,
            router,
            _push_active,
            _wide_push_covers,
            _has_active_local_read_reach,
            _is_push_only_local,
            _has_active_mesh_reader,
            poll_only_if_no_local,
        )

    def _fast_occupancy_plan(self) -> list[tuple[str, list[Any]]]:
        """Return ``[(did, [occupancy PropKey, ...])]`` for unpushed mains-powered occupancy sensors."""
        hub = getattr(self, "hub", None)
        stack = getattr(self, "stack", None)
        if hub is None or stack is None:
            return []
        devices_map = getattr(hub, "devices", None)
        if not isinstance(devices_map, Mapping) or not devices_map:
            return []
        get_sources = getattr(hub, "sources_view", None)
        if not callable(get_sources):
            get_sources = getattr(hub, "sources", None)
        if not callable(get_sources):
            return []
        spec_for = getattr(hub, "spec_for", None)
        excluded = getattr(self, "excluded", ()) or ()
        (
            _wide_push,
            per_device,
            push_only_per_device,
            _local_transports,
            router,
            _push_active,
            _wide_push_covers,
            _has_active_local_read_reach,
            _is_push_only_local,
            _has_active_mesh_reader,
            poll_only_if_no_local,
        ) = self._poll_transport_context()
        pins_map = getattr(router, "_pins", None) if router is not None else None
        backoff_map = getattr(self, "_fast_occ_backoff", None)
        now = time.monotonic()

        from unihome.core.types import PropKey

        def _key_pushed(tdid: str, k: Any, tsrcs: set[str], tpin: Any) -> bool:
            siid, piid = k.siid, k.piid
            for src_kind in tsrcs & per_device.keys():
                for t in per_device[src_kind]:
                    if not _push_active(t, tdid):
                        continue
                    has_pk = getattr(t, "has_pushed_key", None)
                    if callable(has_pk):
                        if has_pk(tdid, siid, piid):
                            return True
                    else:
                        has_vp = getattr(t, "has_verified_push", None)
                        if callable(has_vp):
                            if has_vp(tdid):
                                return True
                        elif t.has_push(tdid):
                            return True
            if ("cloud_http" in tsrcs or "cloud_mqtt" in tsrcs) and tpin in (None, "cloud_http", "cloud_mqtt"):
                for t in push_only_per_device:
                    has_pk = getattr(t, "has_pushed_key", None)
                    if callable(has_pk):
                        if has_pk(tdid, siid, piid):
                            return True
                    else:
                        has_vp = getattr(t, "has_verified_push", None)
                        if callable(has_vp) and has_vp(tdid):
                            return True
            return False

        plan: list[tuple[str, list[Any]]] = []
        for did, info in list(devices_map.items()):
            raw_srcs = get_sources(did)
            if not raw_srcs or did in excluded or did.startswith("blt.") or info is None:
                continue
            if _is_sleepy_or_passive_device(hub, did, info):
                continue
            proto = str(getattr(info, "protocol", "") or "").strip().lower()
            if proto in ("ble", "bt"):
                continue
            model_low = str(getattr(info, "model", "") or "").strip().lower()
            spec = spec_for(did) if callable(spec_for) else None
            svc_names: set[str] = set()
            if spec is not None:
                services = getattr(spec, "services", None)
                if isinstance(services, Mapping):
                    svc_names = {
                        str(getattr(s, "name", "") or "").lower()
                        for s in services.values()
                    }
                if "battery" in svc_names:
                    continue
                if any(
                    str(getattr(getattr(p, "urn", None), "name", "") or "").lower() == "battery-level"
                    for p in spec.iter_props()
                ):
                    continue
            is_mains_occ = model_low in _MAINS_OCCUPANCY_MODELS or (
                spec is not None
                and "occupancy-sensor" in svc_names
                and proto in ("mesh", "ble_mesh", "wifi", "zigbee")
            )
            if not is_mains_occ:
                continue
            if isinstance(backoff_map, Mapping):
                bo = backoff_map.get(did)
                if bo is not None and now < bo[1]:
                    continue
            srcs = {sa.kind_str(s) for s in raw_srcs}
            if _wide_push_covers(did, srcs):
                continue
            if poll_only_if_no_local and _has_active_local_read_reach(did) and not _is_push_only_local(did):
                continue

            occ_keys: list[Any] = []
            if spec is not None:
                pairs = sorted(
                    {
                        (int(p.siid), int(p.piid))
                        for p in spec.iter_props()
                        if p.readable
                        and (
                            str(getattr(getattr(p, "urn", None), "name", "") or "").lower() in _OCCUPANCY_PROP_NAMES
                            or str(getattr(p, "name", "") or "").lower() in _OCCUPANCY_PROP_NAMES
                        )
                    }
                )
                occ_keys = [PropKey(did, s, p) for s, p in pairs]
            if not occ_keys and model_low in _MAINS_OCCUPANCY_MODELS:
                fs, fp = _MAINS_OCCUPANCY_FALLBACK_KEY.get(model_low, (2, 1))
                occ_keys = [PropKey(did, fs, fp)]
            if not occ_keys:
                continue

            pin = pins_map.get(did) if isinstance(pins_map, Mapping) else None
            missing_keys = [k for k in occ_keys if not _key_pushed(did, k, srcs, pin)]
            if missing_keys:
                plan.append((did, missing_keys))
        return plan

    def _has_fast_occupancy_targets(self) -> bool:
        return bool(self._fast_occupancy_plan())

    async def async_poll_fast_occupancy_once(self) -> int:
        plan = self._fast_occupancy_plan()
        if not plan:
            return 0
        fast_bo = getattr(self, "_fast_occ_backoff", None)
        if fast_bo is None:
            fast_bo = self._fast_occ_backoff = {}

        def _back_off(did: str) -> None:
            prev = fast_bo.get(did)
            fails = (prev[0] if prev is not None else 0) + 1
            delay = min(300.0, 10.0 * (2 ** min(fails - 1, 5)))
            fast_bo[did] = (fails, time.monotonic() + delay)

        def _notify_ok(did: str, pvs: Iterable[Any]) -> bool:
            pairs = list(dict.fromkeys(
                (pv.key.siid, pv.key.piid)
                for pv in pvs
                if getattr(pv, "code", -1) == 0 and getattr(pv, "key", None) is not None
            ))
            if not pairs:
                return False
            fast_bo.pop(did, None)
            try:
                self._notify_props_batch(did, pairs)
            except Exception:
                _LOG.debug("fast occupancy notify for %s failed", did)
            return True

        all_keys = list(dict.fromkeys(k for _did, keys in plan for k in keys))
        if not all_keys:
            return 0
        get_props = getattr(self.hub, "get_props", None)
        if callable(get_props):
            try:
                res = await get_props(all_keys)
            except Exception as e:
                _LOG.debug("fast occupancy poll failed: %s", type(e).__name__)
                for did, _keys in plan:
                    _back_off(did)
                return 0
            by_did: dict[str, list[Any]] = {}
            for pv in res or ():
                k = getattr(pv, "key", None)
                if k is not None:
                    by_did.setdefault(k.did, []).append(pv)
            ok_count = 0
            for did, _keys in plan:
                if _notify_ok(did, by_did.get(did, ())):
                    ok_count += 1
                else:
                    _back_off(did)
            return ok_count

        refresh = getattr(self.hub, "refresh", None)
        if not callable(refresh):
            return 0
        ok_count = 0
        for did, _keys in plan:
            try:
                res = await refresh(did)
            except Exception:
                _back_off(did)
                continue
            if res and _notify_ok(did, res):
                ok_count += 1
            else:
                _back_off(did)
        return ok_count

    async def async_poll_once(self) -> int:
        (
            wide_push,
            per_device,
            push_only_per_device,
            local_transports,
            router,
            _push_active,
            _wide_push_covers,
            _has_active_local_read_reach,
            _is_push_only_local,
            _has_active_mesh_reader,
            poll_only_if_no_local,
        ) = self._poll_transport_context()

        has_recent_push = getattr(router, "has_recent_push", None)
        fresh = has_recent_push if callable(has_recent_push) else getattr(router, "push_sources", None)
        sources_view = getattr(self.hub, "sources_view", None)
        get_sources = sources_view if callable(sources_view) else self.hub.sources
        hub_dev = getattr(self.hub, "device", None)
        poll_backoff = getattr(self, "_poll_backoff", None)
        if poll_backoff is None:
            poll_backoff = self._poll_backoff = {}
        poll_interval = int(getattr(self, "_poll_interval", 0) or 0)
        poll_fresh_s = max(float(poll_interval or 0), 30.0)
        last_seen_map = getattr(self, "last_seen", None)
        if not isinstance(last_seen_map, Mapping):
            last_seen_map = {}
        now = time.monotonic()
        now_wall = time.time()
        eligible: list[str] = []
        eligible_srcs: dict[str, set[str]] = {}
        meter_dids: list[str] = []
        meter_srcs: dict[str, set[str]] = {}
        unpushed_dids: list[str] = []
        local_mips_push_dids: list[str] = []

        def _has_local_mips_push(tdid: str, tsrcs: set[str]) -> bool:
            for t in wide_push:
                fn = getattr(t, "is_local_mips_push", None)
                if callable(fn) and _push_active(t, tdid):
                    with contextlib.suppress(Exception):
                        if fn(tdid):
                            return True
            for sk in tsrcs & per_device.keys():
                for t in per_device[sk]:
                    fn = getattr(t, "is_local_mips_push", None)
                    if callable(fn) and _push_active(t, tdid):
                        with contextlib.suppress(Exception):
                            if fn(tdid):
                                return True
            return False

        devices_map = self.hub.devices
        for did in list(devices_map):
            raw_srcs = get_sources(did)
            if not raw_srcs or did in self.excluded:
                continue
            srcs = {sa.kind_str(s) for s in raw_srcs}
            info = devices_map.get(did) if isinstance(devices_map, Mapping) else (hub_dev(did) if callable(hub_dev) else None)
            if _wide_push_covers(did, srcs):
                if (
                    not _is_sleepy_or_passive_device(self.hub, did, info)
                    and _has_local_mips_push(did, srcs)
                ):
                    backoff = poll_backoff.get(did)
                    if backoff is None or now >= backoff[1]:
                        local_mips_push_dids.append(did)
                continue      # transport-wide push covers every prop of the device
            if _is_sleepy_or_passive_device(self.hub, did, info):
                continue
            backoff = poll_backoff.get(did)
            backed_off = backoff is not None and now < backoff[1]
            def _transport_push_verified(t: Any, tdid: str) -> bool:
                check = getattr(t, "has_verified_push", None)
                if callable(check):
                    return bool(check(tdid))
                return bool(t.has_push(tdid))

            fresh_skip = (
                any(
                    _transport_push_verified(t, did) and _push_active(t, did)
                    for k in srcs & per_device.keys()
                    for t in per_device[k]
                )
                or (
                    bool(push_only_per_device)
                    and ("cloud_http" in srcs or "cloud_mqtt" in srcs)
                    and any(_transport_push_verified(t, did) and _push_active(t, did) for t in push_only_per_device)
                )
                or (callable(fresh) and self._pushed_recently(fresh, did))
            )
            if not fresh_skip:
                if poll_only_if_no_local and self._has_local_reach(local_transports, did):
                    if (
                        poll_interval > 0
                        and not backed_off
                        and ("cloud_http" in srcs or "cloud_mqtt" in srcs or _has_active_mesh_reader(did))
                        and _is_push_only_local(did)
                    ):
                        unpushed_dids.append(did)
                    continue
                if poll_interval > 0:
                    last_ts = float(last_seen_map.get(did, 0.0) or 0.0)
                    if last_ts > 0.0 and (now_wall - last_ts) < poll_fresh_s * 0.85:
                        fresh_skip = True
            if fresh_skip:
                if poll_interval > 0 and not backed_off:
                    meter_dids.append(did)
                    meter_srcs[did] = srcs
                    if ("cloud_http" in srcs or "cloud_mqtt" in srcs or _has_active_mesh_reader(did)) and _is_push_only_local(did):
                        unpushed_dids.append(did)
                if not backed_off and _has_local_mips_push(did, srcs):
                    local_mips_push_dids.append(did)
                continue
            if backed_off:
                continue
            eligible.append(did)
            eligible_srcs[did] = srcs

        meter_at = getattr(self, "_meter_poll_at", None)
        if meter_at is None:
            meter_at = self._meter_poll_at = {}
        meter_jobs: list[tuple[str, list[Any]]] = []
        if meter_dids:
            for did in meter_dids:
                if (now - float(meter_at.get(did, 0.0) or 0.0)) < poll_fresh_s * 0.85:
                    continue
                keys = [
                    k
                    for k in self._meter_keys(did)
                    if self._meter_stale(k, now, poll_fresh_s * 0.85)
                ]
                if keys:
                    meter_jobs.append((did, keys))

        unpushed_at = getattr(self, "_unpushed_poll_at", None)
        if unpushed_at is None:
            unpushed_at = self._unpushed_poll_at = {}
        unpushed_jobs: list[tuple[str, list[Any]]] = []
        if unpushed_dids and callable(getattr(self.hub, "spec_for", None)):
            from unihome.core.types import PropKey

            spec_for_fn = self.hub.spec_for
            active_keys_fn = getattr(self, "_active_refresh_keys", None)
            meter_key_map = {
                did: {(k.siid, k.piid) for k in mkeys}
                for did, mkeys in meter_jobs
            }
            push_key_checkers = list(
                dict.fromkeys(
                    t
                    for t in (*local_transports, *push_only_per_device, *(t for ts in per_device.values() for t in ts))
                    if callable(getattr(t, "has_pushed_key", None))
                )
            )
            for did in unpushed_dids:
                if (now - float(unpushed_at.get(did, 0.0) or 0.0)) < poll_fresh_s * 0.85:
                    continue
                spec = spec_for_fn(did)
                if spec is None:
                    continue
                already_meter = meter_key_map.get(did, ())
                rkeys = [
                    PropKey(did, p.siid, p.piid)
                    for p in spec.iter_props()
                    if p.readable and (p.siid, p.piid) not in already_meter
                ]
                if callable(active_keys_fn) and rkeys:
                    filtered = active_keys_fn(did, rkeys)
                    if filtered:
                        rkeys = filtered
                if not rkeys:
                    continue
                active_checkers = [
                    t
                    for t in push_key_checkers
                    if _push_active(t, did)
                    and (not callable(getattr(t, "can_reach", None)) or t.can_reach(did))
                ]
                if not active_checkers:
                    continue
                missing_keys = [
                    k
                    for k in rkeys
                    if not any(t.has_pushed_key(did, k.siid, k.piid) for t in active_checkers)
                ]
                if missing_keys:
                    unpushed_jobs.append((did, missing_keys))

        catchup_at = getattr(self, "_catchup_poll_at", None)
        if catchup_at is None:
            catchup_at = self._catchup_poll_at = {}
        catchup_jobs: list[tuple[str, list[Any]]] = []
        select_catchup = getattr(self.hub, "select_catchup_keys", None)
        if (
            local_mips_push_dids
            and callable(select_catchup)
            and callable(getattr(self.hub, "spec_for", None))
            and callable(getattr(self.hub, "get_props", None))
        ):
            from unihome.core.types import PropKey

            spec_for_cu = self.hub.spec_for
            active_keys_cu = getattr(self, "_active_refresh_keys", None)
            meter_key_cu = {
                did: {(k.siid, k.piid) for k in mkeys}
                for did, mkeys in meter_jobs
            }
            unpushed_key_cu = {
                did: {(k.siid, k.piid) for k in ukeys}
                for did, ukeys in unpushed_jobs
            }
            stale_ttl_s = max(poll_fresh_s * 6.0, 600.0)
            for did in local_mips_push_dids:
                spec = spec_for_cu(did)
                if spec is None:
                    continue
                already = set(meter_key_cu.get(did, ())) | set(unpushed_key_cu.get(did, ()))
                rkeys = [
                    PropKey(did, p.siid, p.piid)
                    for p in spec.iter_props()
                    if p.readable and (p.siid, p.piid) not in already
                ]
                if callable(active_keys_cu) and rkeys:
                    filtered = active_keys_cu(did, rkeys)
                    if filtered:
                        rkeys = filtered
                if not rkeys:
                    continue
                need_keys, reason = select_catchup(
                    did,
                    rkeys,
                    stale_after_s=stale_ttl_s,
                    write_confirm_grace_s=3.0,
                    now=now,
                )
                if not need_keys:
                    continue
                if reason == "stale" and (now - float(catchup_at.get(did, 0.0) or 0.0)) < poll_fresh_s * 0.85:
                    continue
                catchup_jobs.append((did, need_keys))

        if not eligible and not meter_jobs and not unpushed_jobs and not catchup_jobs:
            return 0

        def _is_cloud_routed(did: str, srcs: set[str]) -> bool:
            if not ("cloud_http" in srcs or "cloud_mqtt" in srcs):
                return False
            cands_fn = getattr(router, "candidates", None)
            if callable(cands_fn):
                with contextlib.suppress(Exception):
                    cands = cands_fn(did, "read")
                    if cands:
                        return sa.kind_str(cands[0].kind) in ("cloud_http", "cloud_mqtt")
            return not self._has_local_reach(local_transports, did)

        can_batch_cloud = callable(getattr(self.hub, "get_props", None))
        spec_for_fn = getattr(self.hub, "spec_for", None)
        active_keys_fn = getattr(self, "_active_refresh_keys", None)
        cloud_eligible_dids: list[str] = []
        non_batched_eligible: list[str] = []
        cloud_meter_dids: list[str] = []
        cloud_unpushed_dids: list[str] = []
        non_batched_meter_jobs: list[tuple[str, list[Any]]] = []
        all_cloud_keys: list[Any] = []

        if can_batch_cloud:
            from unihome.core.types import PropKey

            for did in eligible:
                srcs = eligible_srcs.get(did, set())
                spec = spec_for_fn(did) if callable(spec_for_fn) else None
                if spec is not None and _is_cloud_routed(did, srcs):
                    rkeys = [PropKey(did, p.siid, p.piid) for p in spec.iter_props() if p.readable]
                    if callable(active_keys_fn):
                        filtered = active_keys_fn(did, rkeys)
                        if filtered:
                            rkeys = filtered
                    if rkeys:
                        cloud_eligible_dids.append(did)
                        all_cloud_keys.extend(rkeys)
                else:
                    non_batched_eligible.append(did)

            for did, keys in meter_jobs:
                srcs = meter_srcs.get(did, set())
                if _is_cloud_routed(did, srcs):
                    meter_at[did] = now
                    cloud_meter_dids.append(did)
                    all_cloud_keys.extend(keys)
                else:
                    non_batched_meter_jobs.append((did, keys))

            for did, keys in unpushed_jobs:
                unpushed_at[did] = now
                cloud_unpushed_dids.append(did)
                all_cloud_keys.extend(keys)
        else:
            non_batched_eligible = eligible
            non_batched_meter_jobs = meter_jobs

        sem = asyncio.Semaphore(4)

        def _back_off(did: str) -> None:
            prev = poll_backoff.get(did)
            fails = (prev[0] if prev is not None else 0) + 1
            base = max(15.0, float(poll_interval or 60))
            delay = min(1800.0, base * (2 ** min(fails - 1, 5)))
            poll_backoff[did] = (fails, time.monotonic() + delay)

        def _notify_read(did: str, pvs: Iterable[Any]) -> None:
            pairs = list(dict.fromkeys(
                (pv.key.siid, pv.key.piid)
                for pv in pvs
                if getattr(pv, "code", -1) == 0 and getattr(pv, "key", None) is not None
            ))
            if not pairs:
                return
            try:
                self._notify_props_batch(did, pairs)
            except Exception:
                _LOG.debug("poll notify for %s failed", did)

        async def _run_poll_op(fn_call: Any, label: str, ok_ret: int, did: str) -> int:
            async with sem:
                try:
                    res = await fn_call()
                except Exception as e:
                    _LOG.debug("%s of %s failed: %s", label, did, type(e).__name__)
                    _back_off(did)
                    return 0
                if res and not any(getattr(pv, "code", -1) == 0 for pv in res):
                    _back_off(did)
                    return 0
                poll_backoff.pop(did, None)
                _notify_read(did, res or ())
                return ok_ret

        async def _run_cloud_batch() -> int:
            dedup_keys = list(dict.fromkeys(all_cloud_keys))
            if not dedup_keys:
                return 0
            try:
                res = await self.hub.get_props(dedup_keys)
            except Exception as e:
                _LOG.debug("batched cloud poll failed: %s", type(e).__name__)
                for did in cloud_eligible_dids:
                    _back_off(did)
                for did in cloud_meter_dids:
                    _back_off(did)
                for did in cloud_unpushed_dids:
                    _back_off(did)
                return 0
            by_did: dict[str, list[Any]] = {}
            for pv in res or ():
                k = getattr(pv, "key", None)
                if k is not None:
                    by_did.setdefault(k.did, []).append(pv)
            ok_count = 0
            eligible_set = set(cloud_eligible_dids)
            for did in cloud_eligible_dids:
                pvs = by_did.get(did, ())
                if pvs and not any(getattr(pv, "code", -1) == 0 for pv in pvs):
                    _back_off(did)
                    continue
                poll_backoff.pop(did, None)
                _notify_read(did, pvs)
                ok_count += 1
            for did in cloud_meter_dids:
                if did in eligible_set:
                    continue
                pvs = by_did.get(did, ())
                if pvs and not any(getattr(pv, "code", -1) == 0 for pv in pvs):
                    _back_off(did)
                    continue
                poll_backoff.pop(did, None)
                _notify_read(did, pvs)
            seen_dids = eligible_set | set(cloud_meter_dids)
            for did in cloud_unpushed_dids:
                if did in seen_dids:
                    continue
                seen_dids.add(did)
                pvs = by_did.get(did, ())
                if pvs and not any(getattr(pv, "code", -1) == 0 for pv in pvs):
                    _back_off(did)
                    continue
                poll_backoff.pop(did, None)
                _notify_read(did, pvs)
            return ok_count

        def _poll_one(did: str) -> Any:
            return _run_poll_op(lambda: self.hub.refresh(did), "poll", 1, did)

        def _meter_one(did: str, keys: list[Any]) -> Any:
            meter_at[did] = time.monotonic()
            return _run_poll_op(lambda: self.hub.get_props(keys), "meter read", 0, did)

        def _catchup_one(did: str, keys: list[Any]) -> Any:
            catchup_at[did] = time.monotonic()

            async def _do_catchup() -> Any:
                res = await self.hub.get_props(keys)
                if res and any(getattr(pv, "code", -1) == 0 for pv in res):
                    clear_rec = getattr(self.hub, "clear_recovery_needed", None)
                    if callable(clear_rec):
                        clear_rec(did)
                return res

            return _run_poll_op(_do_catchup, "catch-up read", 0, did)

        ops = [
            *(_poll_one(did) for did in non_batched_eligible),
            *(_meter_one(did, keys) for did, keys in non_batched_meter_jobs),
            *(_catchup_one(did, keys) for did, keys in catchup_jobs),
        ]
        if all_cloud_keys:
            ops.append(_run_cloud_batch())
        if not ops:
            return 0
        results = await asyncio.gather(*ops)
        return sum(results)

    def _meter_stale(self, key: Any, now: float, max_age: float) -> bool:
        """True when ``key`` has no cached value newer than ``max_age`` seconds."""
        cached = getattr(getattr(self, "hub", None), "cached", None)
        cur = cached(key) if callable(cached) else None
        ts = getattr(cur, "ts", None)
        return not isinstance(ts, (int, float)) or (now - float(ts)) >= max_age

    def _meter_keys(self, did: str) -> list[Any]:
        """Readable cumulative-energy props (MIoT ``power-consumption``) of ``did``."""
        spec_for = getattr(getattr(self, "hub", None), "spec_for", None)
        spec = spec_for(did) if callable(spec_for) else None
        if spec is None:
            return []
        from unihome.core.types import PropKey

        return [
            PropKey(did, p.siid, p.piid)
            for p in spec.iter_props()
            if p.readable and getattr(p.urn, "name", "") == "power-consumption"
        ]

    @staticmethod
    def _has_local_reach(local_transports: list[Any], did: str) -> bool:
        for t in local_transports:
            can_reach = getattr(t, "can_reach", None)
            if callable(can_reach):
                try:
                    if can_reach(did):
                        return True
                except Exception:
                    continue
        return False

    @staticmethod
    def _pushed_recently(fresh: Any, did: str) -> bool:
        try:
            return bool(fresh(did))
        except Exception:
            return False

    async def async_stop(self) -> None:
        self._stopped = True
        local_ev = getattr(self, "_local_ready_ev", None)
        if local_ev is not None:
            local_ev.set()
        self.supervisor.stop()
        self.supervisor.issues.clear_all()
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
        er_handles = getattr(self, "_enable_refresh_handles", None)
        if er_handles:
            for handle in er_handles.values():
                handle.cancel()
            er_handles.clear()
        poll_task, self._poll_task = self._poll_task, None
        if poll_task is not None and not poll_task.done():
            poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await poll_task
        self._poll_backoff.clear()
        fast_bo = getattr(self, "_fast_occ_backoff", None)
        if fast_bo is not None:
            fast_bo.clear()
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
        stop_timeout = max(0.02, float(getattr(self, "_STOP_TIMEOUT_S", 5.0) or 5.0))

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
        if getattr(self, "light_groups", None) is not None:
            await _bounded_stop("light group manager", self.light_groups.async_stop)
        if self.attached_video is not None:
            await _bounded_stop("video manager", self.attached_video.async_stop)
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
        if self.attached_sgcc is not None:
            await _bounded_stop("sgcc hub", self.attached_sgcc.async_close)
        if getattr(self, "_router_ble", None) is not None:
            await _bounded_stop(
                "router BLE proxy manager",
                lambda: self._router_ble.stop(restore_router=False),
            )
        me = asyncio.current_task()
        tasks = [t for t in tuple(self._tasks) if t is not me and not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            try:
                async with asyncio.timeout(3.0):
                    await asyncio.gather(*tasks, return_exceptions=True)
            except TimeoutError:
                _LOG.warning("runtime background tasks did not finish within 3.0s")
        self._tasks.clear()
        self._seed_load_task = None
        mgr = getattr(self, "manager", None)
        trim_mgr = getattr(mgr, "trim_caches", None)
        if callable(trim_mgr):
            with contextlib.suppress(Exception):
                trim_mgr(panel_active=False)
        heavy_read_at = getattr(self, "_heavy_read_at", None)
        if heavy_read_at is not None:
            heavy_read_at.clear()
        for cache_attr in ("_dev_reg_sig", "_active_product_names", "_known_catalog_models", "_ble_checked_unknown_macs"):
            cache_obj = getattr(self, cache_attr, None)
            if cache_obj is not None:
                cache_obj.clear()
        router = getattr(getattr(self, "stack", None), "router", None)
        if router is not None and getattr(self, "hass", None) is not None:
            await _bounded_stop("latency seed save", lambda: async_save_seeds(self.hass, router), min(3.0, stop_timeout))
        try:
            await _bounded_stop("transport stack", self.stack.stop, max(stop_timeout, min(8.0, stop_timeout * 1.6)))
        finally:
            close = getattr(self.account, "async_close", None)
            if callable(close):
                await _bounded_stop("cloud account", close, stop_timeout)

    def _spawn(self, coro: Any) -> asyncio.Task[Any] | None:
        if getattr(self, "_stopped", False):
            if asyncio.iscoroutine(coro):
                coro.close()
            return None
        t = self.hass.async_create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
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
            self._spawn(async_save_seeds(self.hass, router))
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
            await self._async_add_dids_paced(dids, batch_size=24, concurrency=6, pause_s=0.04)
            if getattr(self, "_stopped", False):
                return
            self.apply_pins()
            if self._has_panel_subs():
                with contextlib.suppress(Exception):
                    self.panel_push("devices", self.devices_payload())
            if getattr(self, "entry", None) is not None and self.option("auto_enable_switch_flex_mode", False):
                self.schedule_switch_flex_mode()
            self._schedule_memory_trim()
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOG.debug("deferred batch device add stopped early", exc_info=True)

    async def async_add_all(self, *, background_threshold: int = 0) -> int:
        await self._async_ensure_seeds()
        await self._async_sync_transport_exclusions()

        included_dids = [did for did in list(self.hub.devices) if not self._judge(did)]

        def _priority_key(did: str) -> tuple[int, int]:
            dev = self.hub.device(did)
            model = str(getattr(dev, "model", "") or "").lower()
            is_gw = 0 if any(tok in model for tok in (".gateway.", ".hub", ".router.")) else 1
            has_spec = 0 if self.hub.spec_for(did) is not None else 1
            return (is_gw, has_spec)

        included_dids.sort(key=_priority_key)
        self._initial_sync_done = True
        if background_threshold > 0 and len(included_dids) > background_threshold:
            first_count = min(48, background_threshold)
            first_batch = included_dids[:first_count]
            rest_batch = included_dids[first_count:]
            n = await self._async_add_dids_paced(first_batch, batch_size=24, concurrency=6, pause_s=0.04)
            if rest_batch and not getattr(self, "_stopped", False):
                self._spawn(self._async_finish_deferred_add(rest_batch))
            else:
                self._schedule_memory_trim()
            return n
        pause_s = 0.04 if len(included_dids) > 32 else 0.0
        n = await self._async_add_dids_paced(included_dids, batch_size=24, concurrency=6, pause_s=pause_s)
        if getattr(self, "entry", None) is not None and self.option("auto_enable_switch_flex_mode", False):
            self.schedule_switch_flex_mode()
        self._schedule_memory_trim()
        return n

    async def async_apply_switch_flex_mode(
        self, dids: Iterable[str] | None = None, *, force: bool = False
    ) -> dict[str, int]:
        """Enable flex-switch mode on matching relay/wall switches when enabled in options."""
        stats = {"matched": 0, "updated": 0, "skipped": 0, "failed": 0}
        if getattr(self, "entry", None) is None or not self.option("auto_enable_switch_flex_mode", False) or getattr(self, "_stopped", False):
            return stats
        if self._flex_applied is None:
            self._flex_applied = set()
        targets = list(dids) if dids is not None else list(self.hub.devices)
        if force:
            if dids is None:
                self._flex_applied.clear()
            else:
                for d in targets:
                    self._flex_applied.discard(d)
        sem = asyncio.Semaphore(4)

        async def _apply_one(did: str) -> None:
            if getattr(self, "_stopped", False) or did in self.excluded:
                return
            if not force and did in self._flex_applied:
                return
            async with sem:
                if getattr(self, "_stopped", False) or did in self.excluded:
                    return
                info = self.hub.device(did)
                if info is None:
                    return
                spec = self.hub.spec_for(did)
                if spec is None and dids is None:
                    with contextlib.suppress(Exception):
                        spec = await self.hub.ensure_spec(did)
                hit = find_switch_flex_prop(spec, getattr(info, "model", ""))
                if hit is None:
                    return
                stats["matched"] += 1
                siid, piid, target_val = hit
                cur = self.value(did, siid, piid)
                already_set = cur is not None and (
                    (isinstance(target_val, bool) and cur is target_val)
                    or (
                        not isinstance(target_val, bool)
                        and not isinstance(cur, bool)
                        and str(cur) == str(target_val)
                    )
                )
                if already_set:
                    self._flex_applied.add(did)
                    stats["skipped"] += 1
                    return
                try:
                    await self.async_set(did, {(siid, piid): target_val})
                    self._flex_applied.add(did)
                    stats["updated"] += 1
                except Exception:
                    stats["failed"] += 1
                    _LOG.debug("auto flex switch apply failed for %s", did, exc_info=True)

        await asyncio.gather(*(_apply_one(did) for did in targets))
        return stats

    def schedule_switch_flex_mode(self, dids: Iterable[str] | None = None, *, force: bool = False) -> None:
        """Schedule background flex-mode application if runtime has started and is not stopped."""
        if getattr(self, "_stopped", False) or getattr(self, "entry", None) is None or not self.option("auto_enable_switch_flex_mode", False):
            return
        self._spawn(self.async_apply_switch_flex_mode(dids, force=force))

    async def async_assign_esphome_rooms(self, node_ids: Iterable[str] | None = None) -> int:
        """Infer and assign HA areas to roomless ESPHome nodes via official takeover or BLE proximity."""
        is_esp_on = (
            self.is_esphome_enabled()
            if callable(getattr(self, "is_esphome_enabled", None))
            else esphome_enabled(getattr(getattr(self, "entry", None), "options", None))
        )
        if (
            getattr(self, "_stopped", False)
            or getattr(self, "entry", None) is None
            or not self.option("auto_assign_ble_mesh_room", True)
            or not is_esp_on
        ):
            return 0
        rt_dict = getattr(self, "__dict__", {})
        esp = rt_dict.get("_esphome") if "_esphome" in rt_dict else getattr(self, "esphome", None)
        if esp is None or not callable(getattr(esp, "node_ids", None)):
            return 0
        from homeassistant.helpers import area_registry as ar, device_registry as dr
        from .bridges.esphome import EspHomeHaBridge
        from .core.proximity_room import resolve_esphome_proxy_room

        dev_reg = dr.async_get(self.hass)
        area_reg = ar.async_get(self.hass)
        all_nids = list(esp.node_ids())
        if node_ids is None:
            self._last_esphome_room_assign_ts = time.monotonic()
            self._known_esphome_room_nids = set(all_nids)
        targets = list(node_ids) if node_ids is not None else all_nids
        assigned = 0
        for nid in targets:
            if getattr(self, "_stopped", False):
                break
            spec = esp.get_spec(nid) if callable(getattr(esp, "get_spec", None)) else None
            dinfo = esp.device_info(nid) if callable(getattr(esp, "device_info", None)) else {}
            mac = _util.norm_mac_colon(str((dinfo or {}).get("mac_address") or getattr(spec, "mac", "") or ""))
            did = f"esphome:{mac.upper()}" if mac else f"esphome:{nid}"
            if did in self.excluded or f"esphome:{mac}" in self.excluded or f"esphome:{nid}" in self.excluded:
                continue
            dev = None
            for ident_key in dict.fromkeys(
                k for k in (f"esphome:{mac.upper()}" if mac else "", did, f"esphome:{mac}" if mac else "", f"esphome:{nid}") if k
            ):
                dev = _util.get_device_by_did(dev_reg, ident_key, getattr(self.entry, "entry_id", None))
                if dev is not None:
                    break
            if dev is None or getattr(dev, "area_id", None):
                continue
            if mac and EspHomeHaBridge.adopt_official_esphome_area(
                self.hass,
                mac,
                spec=spec,
                dinfo=dinfo,
                dev_reg=dev_reg,
                entry_id=getattr(self.entry, "entry_id", None),
            ):
                assigned += 1
                continue
            res = resolve_esphome_proxy_room(self, nid, dev_reg=dev_reg, area_reg=area_reg)
            if res is None:
                continue
            room_name, _home_name, why = res
            area = area_reg.async_get_or_create(room_name)
            dev_reg.async_update_device(dev.id, area_id=area.id)
            assigned += 1
            _LOG.info("Auto-assigned ESPHome node %s (%s) to room %s (%s)", nid, did, room_name, why)
        if assigned and not getattr(self, "_stopped", False) and getattr(self, "_panel_subs", None):
            with contextlib.suppress(Exception):
                self.panel_push("devices", self.devices_payload())
                self.panel_push("ecosystems", self.ecosystems_payload())
        return assigned

    async def _async_get_cloud_room_map(self, acct: Any) -> dict[str, tuple[str, str]]:
        """Fetch and cache ``{did: (room_name, home_name)}`` per account/region with inflight coalescing."""
        api = getattr(acct, "api", None) if acct is not None else None
        if api is None or not callable(getattr(api, "get_homes", None)):
            return {}
        acct_data = getattr(acct, "data", None)
        cache_key = (
            str(acct_data.get("user_id") or "") if isinstance(acct_data, Mapping) else "",
            str(acct_data.get("region") or "") if isinstance(acct_data, Mapping) else "",
        )
        now = time.monotonic()
        cached = getattr(self, "_cloud_room_cache", None)
        if cached is not None and cached[0] == cache_key and (now - cached[1]) < 60.0:
            return cached[2]

        inflight = getattr(self, "_cloud_room_inflight", None)
        if not isinstance(inflight, dict):
            inflight = {}
            self._cloud_room_inflight = inflight
        fut = inflight.get(cache_key)
        if fut is not None:
            return await asyncio.shield(fut)

        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        inflight[cache_key] = fut
        try:
            room_map: dict[str, tuple[str, str]] = {}
            for h in await api.get_homes() or ():
                if not isinstance(h, Mapping):
                    continue
                hname = str(h.get("name") or "").strip()
                for r in h.get("roomlist") or ():
                    if not isinstance(r, Mapping):
                        continue
                    rname = str(r.get("name") or "").strip()
                    if rname:
                        for rdid in r.get("dids") or ():
                            room_map[str(rdid)] = (rname, hname)
                for hdid in h.get("dids") or ():
                    room_map.setdefault(str(hdid), ("", hname))
            self._cloud_room_cache = (cache_key, time.monotonic(), room_map)
            if not fut.done():
                fut.set_result(room_map)
            return room_map
        except Exception:
            if not fut.done():
                fut.set_result({})
            return {}
        finally:
            if not fut.done():
                fut.set_result({})
            if inflight.get(cache_key) is fut:
                inflight.pop(cache_key, None)

    async def async_assign_ble_mesh_room(self, dids: Iterable[str] | None = None) -> int:
        """Infer and assign the nearest Xiaomi/HA room to roomless BLE/BLE Mesh devices."""
        if getattr(self, "_stopped", False) or getattr(self, "entry", None) is None or not self.option("auto_assign_ble_mesh_room", True):
            return 0
        from homeassistant.helpers import area_registry as ar, device_registry as dr
        from .core.proximity_room import is_ble_or_mesh_device, resolve_nearest_ble_mesh_room

        esp_assigned = 0
        if dids is None:
            esp_assigned = await self.async_assign_esphome_rooms()

        dev_reg = dr.async_get(self.hass)
        area_reg = ar.async_get(self.hass)
        targets = list(dids) if dids is not None else list(self.hub.devices)
        acct = getattr(self, "account", None)
        known_acct_dids = {str(d.did) for d in acct.devices()} if acct is not None else set()
        cloud_room_by_did: dict[str, tuple[str, str]] = {}
        needs_check = any(
            (info := self.hub.device(d)) is not None
            and d not in self.excluded
            and is_ble_or_mesh_device(info)
            and not room_of(info)
            and d not in known_acct_dids
            for d in targets
        )
        if acct is not None:
            if needs_check:
                cloud_room_by_did = await UniHomeRuntime._async_get_cloud_room_map(self, acct)
            else:
                acct_data = getattr(acct, "data", None)
                cache_key = (
                    str(acct_data.get("user_id") or "") if isinstance(acct_data, Mapping) else "",
                    str(acct_data.get("region") or "") if isinstance(acct_data, Mapping) else "",
                )
                cached = getattr(self, "_cloud_room_cache", None)
                if cached is not None and cached[0] == cache_key and (time.monotonic() - cached[1]) < 60.0:
                    cloud_room_by_did = cached[2]

        assigned = 0
        recorded_rooms: list[tuple[str, str, str]] = []
        for did in targets:
            if getattr(self, "_stopped", False) or did in self.excluded:
                continue
            info = self.hub.device(did)
            if not is_ble_or_mesh_device(info) or room_of(info):
                continue
            dev = self._lookup_ha_device(dev_reg, did)
            if dev is None or getattr(dev, "area_id", None):
                continue
            c_hit = cloud_room_by_did.get(did)
            if c_hit is not None and c_hit[0]:
                room_name, home_name, why = c_hit[0], c_hit[1], "xiaomi_cloud"
            else:
                if c_hit is not None and c_hit[1] and isinstance(getattr(info, "extra", None), dict) and not info.extra.get("home"):
                    info.extra["home"] = c_hit[1]
                res = resolve_nearest_ble_mesh_room(self, info)
                if res is None:
                    continue
                room_name, home_name, why = res
            area = area_reg.async_get_or_create(room_name)
            dev_reg.async_update_device(dev.id, area_id=area.id)
            if isinstance(getattr(info, "extra", None), dict):
                info.extra["room"] = room_name
                if home_name and not info.extra.get("home"):
                    info.extra["home"] = home_name
            recorded_rooms.append((did, room_name, home_name))
            assigned += 1
            _LOG.info("Auto-assigned BLE/Mesh device %s to room %s (%s)", did, room_name, why)
        if recorded_rooms and acct is not None:
            batch_fn = getattr(acct, "async_record_device_rooms", None)
            if callable(batch_fn):
                await batch_fn(recorded_rooms)
            elif callable(getattr(acct, "async_record_device_room", None)):
                for r_did, r_room, r_home in recorded_rooms:
                    await acct.async_record_device_room(r_did, r_room, r_home)
        if assigned and not getattr(self, "_stopped", False) and getattr(self, "_panel_subs", None):
            with contextlib.suppress(Exception):
                self.panel_push("devices", self.devices_payload())
        return assigned + esp_assigned

    def apply_ble_discovery_options(self) -> None:
        """Apply live BLE unknown-device adoption settings and wire auto-discovery callback."""
        ble = getattr(getattr(self, "stack", None), "ble", None)
        if ble is None:
            return
        raw_opts = getattr(getattr(self, "entry", None), "options", {}) or {}
        ble_settings = getattr(ble, "settings", None)
        if ble_settings is not None and "ble_accept_unknown_plain" not in raw_opts:
            raw_ble = raw_opts.get("ble")
            if not isinstance(raw_ble, Mapping) or "accept_unknown_plain" not in raw_ble:
                ble_settings.accept_unknown_plain = bool(self.option("ble_auto_discover_join", True))
        ble.on_unknown_device = self._on_unknown_ble_device

    def _on_router_ble_adv(self, adv: Any, proxy_key: str) -> None:
        if getattr(self, "_stopped", False):
            return
        ble = getattr(getattr(self, "stack", None), "ble", None)
        if ble is not None and callable(getattr(ble, "ingest_advertisement", None)):
            ble.ingest_advertisement(adv, source_node=proxy_key)
            return
        pool = getattr(self, "mesh_pool", None)
        adp = getattr(pool, "adapter", None) if pool is not None else None
        if adp is not None and callable(getattr(adp, "ingest_advertisement", None)):
            adp.ingest_advertisement(adv, source_node=proxy_key)

    async def async_reload_router_ble_proxies(
        self,
        rows: Sequence[Mapping[str, Any]] | None = None,
        *,
        restore_removed: bool = True,
    ) -> None:
        """Apply updated ``ble_ssh_proxies`` config and start/stop router tap streams."""
        lock = getattr(self, "_router_ble_lock", None)
        if lock is None:
            lock = self._router_ble_lock = asyncio.Lock()
        async with lock:
            mgr = getattr(self, "router_ble", None)
            if mgr is None or getattr(self, "_stopped", False):
                return
            items = list(rows if rows is not None else (self.option("ble_ssh_proxies") or ()))
            await mgr.async_apply(items, restore_removed=restore_removed)
            pool = getattr(self, "mesh_pool", None)
            if pool is not None and callable(getattr(pool, "set_excluded_sources", None)):
                pool.set_excluded_sources(mgr.proxy_ids())
            if items and not getattr(mgr, "_running", False):
                await mgr.start()
            elif not items and getattr(mgr, "_running", False):
                await mgr.stop(restore_router=False)

    @property
    def mesh_self_healer(self) -> Any:
        """Return lazily instantiated BLE Mesh reset self-healing coordinator."""
        healer = getattr(self, "_mesh_self_healer", None)
        if healer is None:
            from .core.mesh_self_heal import MeshResetSelfHealer

            healer = MeshResetSelfHealer(self)
            self._mesh_self_healer = healer
        return healer

    def _has_mesh_gateway_candidate(self) -> bool:
        """Fast pre-check for a LAN BLE Mesh gateway candidate without importing/creating ``mesh_self_healer``."""
        def _ok(raw_obj: Any) -> bool:
            if isinstance(raw_obj, Mapping):
                did = raw_obj.get("did")
                model = raw_obj.get("model")
                ip = raw_obj.get("localip") or raw_obj.get("ip")
                token = raw_obj.get("token")
            else:
                did = getattr(raw_obj, "did", None)
                model = getattr(raw_obj, "model", None)
                ip = getattr(raw_obj, "ip", None)
                token = getattr(raw_obj, "token", None)
            if not did or not ip or not token or not model:
                return False
            ml = str(model).lower()
            return any(tok in ml for tok in _MESH_GATEWAY_MODEL_TOKENS)

        for info in (getattr(getattr(self, "hub", None), "devices", None) or {}).values():
            if _ok(info):
                return True
        acct = getattr(self, "account", None)
        if acct is not None:
            acct_data = getattr(acct, "data", None)
            if isinstance(acct_data, Mapping):
                for raw in acct_data.get("devices") or ():
                    if _ok(raw):
                        return True
            devs_fn = getattr(acct, "devices", None)
            if callable(devs_fn):
                for info in devs_fn() or ():
                    if _ok(info):
                        return True
        return False

    def _has_router_ble_control(self) -> bool:
        """Return True if at least one enabled SSH router proxy supports MiIO RPC control."""
        for row in self.option("ble_ssh_proxies") or ():
            if isinstance(row, Mapping) and row.get("host") and row.get("control_enabled", True):
                return True
        return False

    def start_ble_mesh_self_heal_watchdog(self, *, interval_s: float = 90.0) -> None:
        """Start periodic 90s LAN gateway poll for factory-reset BLE Mesh switches."""
        if getattr(self, "_stopped", False) or getattr(self, "entry", None) is None:
            return
        if not self.option("ble_mesh_reset_self_heal", True):
            self.stop_ble_mesh_self_heal_watchdog()
            return
        if getattr(self, "_self_heal_watchdog", None) is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def _tick() -> None:
            self._self_heal_watchdog = None
            if getattr(self, "_stopped", False) or not self.option("ble_mesh_reset_self_heal", True):
                return
            acct = getattr(self, "account", None)
            cur_pending = bool(getattr(getattr(self, "_mesh_self_healer", None), "_pending_reset_macs", None))
            if acct is not None and getattr(acct, "api", None) is not None and (
                cur_pending
                or self._has_mesh_gateway_candidate()
                or self._has_router_ble_control()
                or bool(self.ble_discovered_candidates())
            ):
                self._spawn(self.mesh_self_healer.async_check_and_heal(force=False))
            if self.option("auto_assign_ble_mesh_room", True) and self.is_esphome_enabled():
                esp = getattr(self, "_esphome", None)
                if esp is not None and callable(getattr(esp, "node_ids", None)):
                    cur_nids = set(esp.node_ids())
                    if cur_nids:
                        now_m = time.monotonic()
                        known_nids = getattr(self, "_known_esphome_room_nids", None)
                        last_ts = getattr(self, "_last_esphome_room_assign_ts", None)
                        has_new_node = known_nids is None or bool(cur_nids - known_nids)
                        if has_new_node or last_ts is None or (now_m - last_ts) >= 600.0:
                            self._known_esphome_room_nids = cur_nids
                            self._last_esphome_room_assign_ts = now_m
                            self._spawn(self.async_assign_esphome_rooms())
            if not getattr(self, "_stopped", False):
                self.start_ble_mesh_self_heal_watchdog(interval_s=interval_s)

        has_pending = bool(getattr(getattr(self, "_mesh_self_healer", None), "_pending_reset_macs", None))
        delay_s = 25.0 if has_pending else max(15.0, float(interval_s))
        self._self_heal_watchdog = loop.call_later(delay_s, _tick)

    def stop_ble_mesh_self_heal_watchdog(self) -> None:
        """Cancel pending BLE Mesh reset self-heal timer handles."""
        for attr in ("_self_heal_watchdog", "_self_heal_trigger_handle", "_esphome_room_warmup_handle"):
            h = getattr(self, attr, None)
            if h is not None:
                h.cancel()
                setattr(self, attr, None)

    def schedule_ble_mesh_self_heal(self, *, target_mac: str = "", delay_s: float = 1.5, force: bool = False) -> None:
        """Schedule background self-healing for a recently reset known BLE Mesh device."""
        if getattr(self, "_stopped", False):
            return
        if delay_s <= 0.0:
            self._spawn(self.mesh_self_healer.async_check_and_heal(target_mac=target_mac, force=force))
            return
        pending_macs = getattr(self, "_self_heal_pending_mac_set", None)
        if not isinstance(pending_macs, set):
            pending_macs = set()
            self._self_heal_pending_mac_set = pending_macs
        pending_macs.add(str(target_mac or "").strip())
        if force:
            self._self_heal_pending_force = True
        if getattr(self, "_self_heal_trigger_handle", None) is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._self_heal_pending_mac_set.clear()
            self._self_heal_pending_force = False
            self._spawn(self.mesh_self_healer.async_check_and_heal(target_mac=target_mac, force=force))
            return

        def _fire() -> None:
            self._self_heal_trigger_handle = None
            queued = set(getattr(self, "_self_heal_pending_mac_set", ()))
            if isinstance(getattr(self, "_self_heal_pending_mac_set", None), set):
                self._self_heal_pending_mac_set.clear()
            eff_force = bool(getattr(self, "_self_heal_pending_force", False))
            self._self_heal_pending_force = False
            if getattr(self, "_stopped", False):
                return
            non_empty = [m for m in queued if m]
            eff_target = non_empty[0] if (len(non_empty) == 1 and "" not in queued) else ""
            self._spawn(self.mesh_self_healer.async_check_and_heal(target_mac=eff_target, force=eff_force))

        self._self_heal_trigger_handle = loop.call_later(delay_s, _fire)

    async def async_self_heal_ble_mesh(self, *, target_mac: str = "", force: bool = True) -> dict[str, Any]:
        """Run on-demand LAN gateway scan and self-healing for factory-reset BLE Mesh devices."""
        return await self.mesh_self_healer.async_check_and_heal(target_mac=target_mac, force=force)

    def _is_known_mac(self, norm_mac: str) -> bool:
        if not norm_mac:
            return False
        for info in self.hub.devices.values():
            if _util.norm_mac_colon(getattr(info, "mac", "") or "") == norm_mac:
                return True
        acct = getattr(self, "account", None)
        if acct is not None and callable(getattr(acct, "devices", None)):
            for info in acct.devices() or ():
                if _util.norm_mac_colon(getattr(info, "mac", "") or "") == norm_mac:
                    return True
        return False

    def _on_unknown_ble_device(self, rec: Mapping[str, Any]) -> None:
        if getattr(self, "_stopped", False) or getattr(self, "entry", None) is None:
            return
        acct = getattr(self, "account", None)
        if rec.get("unprovisioned"):
            if self.option("ble_mesh_reset_self_heal", True) and acct is not None and getattr(acct, "api", None) is not None:
                norm_mac = _util.norm_mac_colon(rec.get("mac") or "")
                if self._is_known_mac(norm_mac):
                    self.mesh_self_healer.note_reset_detected(norm_mac)
                    self.schedule_ble_mesh_self_heal(target_mac=norm_mac, delay_s=1.5)
            return
        if not self.option("ble_auto_discover_join", True):
            return
        if acct is None or getattr(acct, "api", None) is None:
            return
        rssi = rec.get("rssi")
        if rssi is not None:
            try:
                if float(rssi) < -82.0:
                    return
            except (TypeError, ValueError):
                pass
        now = time.monotonic()
        mac = _util.norm_mac_colon(rec.get("mac") or "") or str(rec.get("mac") or "").strip().lower()
        checked = getattr(self, "_ble_checked_unknown_macs", None)
        if checked is None:
            checked = self._ble_checked_unknown_macs = {}
        if mac:
            prev_ts = checked.get(mac)
            if prev_ts is not None and (now - prev_ts) < 21600.0:
                return
        last_join_ts = getattr(self, "_last_auto_ble_join_ts", None)
        if last_join_ts is not None and (now - float(last_join_ts)) < 900.0:
            return
        if mac:
            if len(checked) >= 256:
                expired = [k for k, ts in checked.items() if (now - ts) >= 21600.0]
                for k in expired:
                    del checked[k]
                if len(checked) >= 512:
                    checked.clear()
            checked[mac] = now
        if getattr(self, "_ble_discover_handle", None) is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._spawn(self.async_discover_and_join_ble_mesh(force=False, include_candidates=False))
            return

        def _fire() -> None:
            self._ble_discover_handle = None
            if not getattr(self, "_stopped", False):
                self._spawn(self.async_discover_and_join_ble_mesh(force=False, include_candidates=False))

        self._ble_discover_handle = loop.call_later(4.0, _fire)

    def schedule_ble_mesh_discover_join(self, *, force: bool = False) -> None:
        """Trigger background incremental BLE/Mesh discovery and auto-join."""
        if getattr(self, "_stopped", False):
            return
        self._spawn(self.async_discover_and_join_ble_mesh(force=force, include_candidates=False))

    def ble_discovered_candidates(self, *, max_age_s: float = 600.0) -> list[dict[str, Any]]:
        """Return nearby unprovisioned or newly spotted BLE/Mesh candidates with predicted rooms."""
        ble = getattr(getattr(self, "stack", None), "ble", None)
        fn = getattr(ble, "unknown_candidates", None) if ble is not None else None
        if not callable(fn):
            return []
        known_by_mac = {
            norm: info
            for info in self.hub.devices.values()
            if (norm := _util.norm_mac_colon(getattr(info, "mac", "") or ""))
        }
        from unihome.transports.gateway_root.converters import catalog as xg3_catalog
        from .core.proximity_room import predict_nearest_room_for_mac

        cat = xg3_catalog.load() if xg3_catalog.is_loaded() else None
        rble = getattr(self, "router_ble", None)
        rble_ids = rble.proxy_ids() if rble is not None and callable(getattr(rble, "proxy_ids", None)) else set()
        rble_label_fn = getattr(rble, "label_for", None) if rble is not None else None
        out: list[dict[str, Any]] = []
        for raw in fn(max_age_s=max_age_s) or ():
            mac = _util.norm_mac_colon(raw.get("mac") or "")
            unprov = bool(raw.get("unprovisioned"))
            is_mesh = bool(raw.get("is_mesh"))
            known_info = known_by_mac.get(mac)
            if not mac or (known_info is not None and not unprov):
                continue
            rssi_val = raw.get("rssi_ewma", raw.get("rssi"))
            if known_info is None and not unprov and not is_mesh and rssi_val is not None:
                try:
                    if float(rssi_val) < -85.0:
                        continue
                except (TypeError, ValueError):
                    pass
            pdid = int(raw.get("pdid") or 0)
            model = str(getattr(known_info, "model", "") or "") if known_info is not None else ""
            if not model and pdid and cat is not None:
                hit = cat.lookup(pdid)
                if hit is not None:
                    model = str(getattr(hit[1], "model", "") or "")
            name = (str(getattr(known_info, "name", "") or "") if known_info is not None else "") or (
                self.product_name(model) if model else ""
            )
            if name == model:
                name = ""
            pred = predict_nearest_room_for_mac(self, mac, is_mesh=is_mesh)
            known_room = (room_of(known_info) or "") if known_info is not None else ""
            best_proxy = str(raw.get("best_proxy") or raw.get("source_node") or "")
            if best_proxy.startswith("router_ble:") or best_proxy in rble_ids:
                proxy_kind = "router_ble"
                proxy_label = (rble_label_fn(best_proxy) if callable(rble_label_fn) else "") or best_proxy
            elif best_proxy == "local":
                proxy_kind = "local"
                proxy_label = best_proxy
            else:
                proxy_kind = "esphome"
                proxy_label = best_proxy
            out.append({
                "mac": mac,
                "pdid": pdid,
                "model": model,
                "name": name,
                "is_mesh": is_mesh,
                "unprovisioned": unprov,
                "factory_reset": known_info is not None,
                "known_name": str(getattr(known_info, "name", "") or "") if known_info is not None else "",
                "known_room": known_room,
                "encrypted": bool(raw.get("encrypted")),
                "rssi": rssi_val,
                "best_proxy": best_proxy,
                "proxy_kind": proxy_kind,
                "proxy_label": proxy_label,
                "predicted_room": known_room or (pred[0] if pred is not None else ""),
                "age_s": raw.get("age_s", 0.0),
            })
        return out

    async def async_discover_and_join_ble_mesh(
        self, *, force: bool = False, include_candidates: bool = True
    ) -> dict[str, Any]:
        """Sync newly paired cloud BLE/Mesh devices, hot-add them to HA, and assign nearest rooms."""
        if getattr(self, "_stopped", False):
            return {"ok": False, "joined_count": 0, "joined_dids": [], "assigned_rooms": 0, "candidates": []}
        lock = getattr(self, "_ble_join_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._ble_join_lock = lock
        async with lock:
            now = time.monotonic()
            last_join_ts = getattr(self, "_last_auto_ble_join_ts", None)
            if not force and last_join_ts is not None and (now - float(last_join_ts)) < 900.0:
                return {
                    "ok": True,
                    "cloud_synced": False,
                    "joined_count": 0,
                    "joined_dids": [],
                    "assigned_rooms": 0,
                    "candidates": self.ble_discovered_candidates() if include_candidates else [],
                }
            self._last_auto_ble_join_ts = now
            self.apply_ble_discovery_options()
            before_dids = set(self.hub.devices)
            sync_res: dict[str, Any] = {"ok": False, "reason": "not_logged_in", "added_dids": [], "updated_keys": 0}
            acct = getattr(self, "account", None)
            inc_fn = getattr(acct, "async_refresh_devices_incremental", None) if acct is not None else None
            if acct is not None and getattr(acct, "api", None) is not None and callable(inc_fn):
                sync_res = await inc_fn()
                applied = False
                with contextlib.suppress(Exception):
                    apply_fn = getattr(self, "_async_apply_account", None)
                    applied = await (
                        apply_fn(acct) if callable(apply_fn) else UniHomeRuntime._async_apply_account(self, acct)
                    )
                if not applied and getattr(getattr(self, "stack", None), "apply_account", None) is None:
                    self.invalidate_ble_cache()
            else:
                self.invalidate_ble_cache()
            cand_dids = (set(self.hub.devices) - before_dids) | {
                str(d) for d in (sync_res.get("added_dids") or ()) if d
            }
            if acct is not None and cand_dids and callable(getattr(self.hub, "merge_devices", None)):
                missing_infos = [
                    dinfo
                    for dinfo in (acct.devices() or ())
                    if getattr(dinfo, "did", "") in cand_dids and self.hub.device(dinfo.did) is None
                ]
                if missing_infos:
                    with contextlib.suppress(Exception):
                        self.hub.merge_devices(None, missing_infos)
            joined_dids = sorted(
                d for d in cand_dids if self.hub.device(d) is not None and d not in self.excluded
            )
            for did in joined_dids:
                with contextlib.suppress(Exception):
                    await self.async_add_device(did, force_retry=True)
            if self.option("ble_mesh_reset_self_heal", True):
                with contextlib.suppress(Exception):
                    await self.mesh_self_healer.async_restore_rebound_devices(
                        added_dids=cand_dids,
                        updated_keys=int(sync_res.get("updated_keys") or 0),
                        updated_key_dids=sync_res.get("updated_key_dids") or (),
                    )
            assigned = 0
            if (joined_dids or force) and getattr(self, "entry", None) is not None and self.option("auto_assign_ble_mesh_room", True):
                assigned = await self.async_assign_ble_mesh_room(joined_dids if joined_dids else None)
            if joined_dids and not getattr(self, "_stopped", False) and getattr(self, "_panel_subs", None):
                with contextlib.suppress(Exception):
                    self.panel_push("devices", self.devices_payload())
            return {
                "ok": True,
                "cloud_synced": bool(sync_res.get("ok")),
                "joined_dids": joined_dids,
                "joined_count": len(joined_dids),
                "updated_keys": int(sync_res.get("updated_keys") or 0),
                "assigned_rooms": assigned,
                "candidates": self.ble_discovered_candidates() if include_candidates else [],
            }

    def schedule_ble_mesh_room_assign(self, dids: Iterable[str] | None = None, *, delay_s: float = 0.0) -> None:
        """Schedule nearest-room inference for roomless BLE/BLE Mesh devices."""
        if getattr(self, "_stopped", False) or getattr(self, "entry", None) is None or not self.option("auto_assign_ble_mesh_room", True):
            return
        if delay_s <= 0.0:
            self._spawn(self.async_assign_ble_mesh_room(dids))
            return
        handles = getattr(self, "_room_assign_handles", None)
        if handles is None:
            handles = self._room_assign_handles = {}
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._spawn(self.async_assign_ble_mesh_room(dids))
            return
        for did in (dids or ()):
            if did in handles:
                continue
            def _fire(target_did: str = did) -> None:
                handles.pop(target_did, None)
                if not getattr(self, "_stopped", False):
                    self._spawn(self.async_assign_ble_mesh_room([target_did]))

            handles[did] = loop.call_later(delay_s, _fire)

    # ---- Localization

    @property
    def language(self) -> str:
        """Language for entity names: HA's own language (Settings > System > General)."""
        lang = getattr(getattr(self.hass, "config", None), "language", None)
        return str(lang or "en")

    async def localize(self, did: str, descs: list[Any]) -> list[Any]:
        """Entity names in the user's language; English (the spec text) when a key is missing."""
        lang = self.language
        if not descs or lang.lower().startswith("en"):
            return descs
        loader = getattr(self.hub, "specs", None)
        spec = self.hub.spec_for(did)
        if spec is not None and hasattr(loader, "translations"):
            try:
                tr = await loader.translations(spec.type, lang)
            except Exception as e:
                _LOG.debug("no translations for %s: %s", did, type(e).__name__)
                tr = {}
            from unihome.core.spec_i18n import localize

            descs = localize(spec, descs, tr or {}, lang=lang)
        if lang.lower().startswith("zh"):
            out: list[Any] = []
            for d in descs:
                if d.name in _ZH_EXTRA:
                    nd = copy.copy(d)
                    nd.name = _ZH_EXTRA[d.name]
                    out.append(nd)
                else:
                    out.append(d)
            return out
        return descs

    def has_gateway_root(self, did: str) -> bool:
        """True when a rooted ``gateway_root`` transport manages ``did``."""
        return self._find_gateway_root(did) is not None

    def _find_gateway_root(self, did: str) -> Any:
        for _name, t in self._router_transports():
            if sa.kind_str(getattr(t, "kind", "")) != "gateway_root":
                continue
            cfg = getattr(t, "config", None)
            bridge = getattr(t, "bridge", None)
            if getattr(cfg, "gateway_did", None) == did:
                return t
            devs = getattr(bridge, "devices", None) or {}
            if did in devs:
                dev = devs[did]
                m = str(getattr(dev, "model", "") or "").lower()
                if m.startswith("lumi.gateway.") or not getattr(dev, "parent_did", None):
                    return t
        return None

    def gateway_mqtt_state(self, did: str) -> tuple[bool | None, dict[str, Any]]:
        """Return ``(connected, attrs)`` for the rooted gateway MQTT bridge of ``did``."""
        t = self._find_gateway_root(did)
        if t is None:
            return None, {}
        cfg = getattr(t, "config", None)
        bridge = getattr(t, "bridge", None)
        health = getattr(t, "health", None)
        connected = bool(getattr(bridge, "connected", False))
        attrs: dict[str, Any] = {
            "host": getattr(cfg, "host", None),
            "port": getattr(cfg, "port", None),
            "state": getattr(health, "state", "connected" if connected else "idle"),
            "devices": len(getattr(bridge, "devices", None) or {}),
            "reconnects": getattr(bridge, "reconnects", 0),
        }
        return connected, {k: v for k, v in attrs.items() if v is not None}

    def register_cloud_stat(self, did: str, stat_key: str, stat_type: str, ratio: float) -> None:
        specs = getattr(self, "_cloud_stat_specs", None)
        if specs is None:
            specs = self._cloud_stat_specs = {}
        first = did not in specs
        specs[did] = (stat_key, stat_type, float(ratio))
        if first and not getattr(self, "_stopped", False) and getattr(self, "hass", None) is not None:
            loop = getattr(self.hass, "loop", None)
            if loop is not None and getattr(self, "_cloud_stat_handle", None) is None:
                self._cloud_stat_handle = loop.call_later(2.0, self._schedule_cloud_stats)

    def _schedule_cloud_stats(self) -> None:
        self._cloud_stat_handle = None
        if getattr(self, "_stopped", False):
            return
        specs = getattr(self, "_cloud_stat_specs", None) or {}
        if not specs:
            return
        self._spawn(self.async_refresh_cloud_stats())
        loop = getattr(self.hass, "loop", None)
        if loop is not None:
            self._cloud_stat_handle = loop.call_later(900.0, self._schedule_cloud_stats)

    def _cloud_http_api(self) -> Any:
        for _name, t in self._router_transports():
            if sa.kind_str(getattr(t, "kind", "")) == "cloud_http":
                api = getattr(t, "api", None)
                if api is not None and callable(getattr(api, "get_statistics", None)):
                    return api
        return None

    def cloud_stat_value(self, did: str, attr: str) -> float | None:
        stats = (getattr(self, "_cloud_stats", None) or {}).get(did)
        if not stats:
            return None
        val = stats.get(attr)
        return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None

    async def async_refresh_cloud_stats(self, dids: Iterable[str] | None = None) -> int:
        """Poll Mi Cloud ``/v2/user/statistics`` for models exposing today/month energy stats."""
        api = self._cloud_http_api()
        specs = dict(getattr(self, "_cloud_stat_specs", None) or {})
        if api is None or not specs:
            return 0
        import datetime as _dt
        import json as _json

        now_dt = _dt.datetime.now().astimezone()
        month_start = now_dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        today_ymd = now_dt.date()
        t_start = int(month_start.timestamp())
        t_end = int(now_dt.timestamp())

        def _parse_val(raw: Any) -> float | None:
            v = raw
            if isinstance(v, str):
                s = v.strip()
                if s.startswith("["):
                    try:
                        v = _json.loads(s)
                    except ValueError:
                        v = s
            if isinstance(v, (list, tuple)) and v:
                v = v[0]
            try:
                num = float(v)
                return num if math.isfinite(num) else None
            except (TypeError, ValueError):
                return None

        stats_store = getattr(self, "_cloud_stats", None)
        if stats_store is None:
            stats_store = self._cloud_stats = {}
        updated = 0
        for did in list(dids or specs):
            spec_tup = specs.get(did)
            if spec_tup is None:
                continue
            stat_key, stat_type, ratio = spec_tup
            rows: list[dict[str, Any]] = []
            for dtype in (stat_type, "stat_day" if stat_type != "stat_day" else "stat_day_v3"):
                try:
                    rows = await api.get_statistics(did, stat_key, data_type=dtype, time_start=t_start, time_end=t_end, limit=31)
                except Exception:
                    rows = []
                if rows:
                    break
            if not rows:
                continue
            today_val = 0.0
            month_sum = 0.0
            seen_today = False
            for row in rows:
                val = _parse_val(row.get("value"))
                ts = row.get("time")
                if val is None:
                    continue
                if isinstance(ts, (int, float)):
                    dt_row = _dt.datetime.fromtimestamp(float(ts), tz=now_dt.tzinfo).date()
                    if dt_row.year == today_ymd.year and dt_row.month == today_ymd.month:
                        month_sum += val * ratio
                    if dt_row == today_ymd:
                        today_val = val * ratio
                        seen_today = True
                else:
                    month_sum += val * ratio
            cur = stats_store.setdefault(did, {})
            cur["power_cost_month"] = round(month_sum, 3)
            if seen_today:
                cur["power_cost_today"] = round(today_val, 3)
            elif "power_cost_today" not in cur:
                cur["power_cost_today"] = 0.0
            updated += 1
            self._notify(did, "cloud_stat", None)
        return updated

    # ---- Display options
    # Binary sensor text/bool mode, cover dead zone and reverse, set per entity and applied live.

    def display(self, unique_id: str, platform: str) -> dict[str, Any]:
        raw = (self.entry.options or {}).get("display")
        body = raw.get(unique_id) if isinstance(raw, Mapping) else None
        if not isinstance(body, Mapping) or not body:
            body = None
        return disp.effective(platform, body)

    def display_row(self, did: str, desc: Any) -> dict[str, Any] | None:
        platform = sa.kind_str(desc.platform)
        if platform not in disp.DEFAULTS:
            return None
        opts = desc.options
        is_btext = bool(opts.get("binary_text")) if opts else False
        key = desc.key.removesuffix(disp.TEXT_SUFFIX) if is_btext else desc.key
        if is_btext and any(d.key == key for d in self.manager.descs.get(did, ())):
            return None                       # "both": the binary row carries the options
        if "display" not in self.__dict__:
            raw = (self.entry.options or {}).get("display")
            if not isinstance(raw, Mapping) or not raw:
                return dict(disp.DEFAULTS[platform])
            body = raw.get(f"{did}_{key}")
            if not isinstance(body, Mapping) or not body:
                return dict(disp.DEFAULTS[platform])
            return disp.effective(platform, body)
        return self.display(f"{did}_{key}", platform)

    def apply_display(self, did: str, descs: list[Any]) -> list[Any]:
        """Add the text twin of binary sensors shown as text; drop the binary one for ``text``."""
        if "display" not in self.__dict__:
            raw = (self.entry.options or {}).get("display")
            if not isinstance(raw, Mapping) or not raw:
                return descs
        out: list[Any] = []
        for d in descs:
            if sa.kind_str(d.platform) != "binary_sensor":
                out.append(d)
                continue
            mode = self.display(f"{did}_{d.key}", "binary_sensor")["binary"]
            if mode in ("bool", "both"):
                out.append(d)
            if mode in ("text", "both"):
                twin = copy.copy(d)
                twin.key = d.key + disp.TEXT_SUFFIX
                twin.primary = False
                twin.options = {**(d.options or {}), "binary_text": True}
                out.append(twin)
        return out

    async def async_apply_display(self, old_options: Mapping[str, Any] | None) -> int:
        old = disp.stored(old_options)
        new = disp.stored(self.entry.options)
        changed = {u for u in set(old) | set(new) if old.get(u) != new.get(u)}
        if not changed:
            return 0
        objects = getattr(self.manager, "objects", None) or {}
        descs_map = getattr(self.manager, "descs", None) or {}
        rebuild: set[str] = set()
        repaint: set[str] = set()
        for uid in changed:
            ent = objects.get(uid)
            did = getattr(ent, "did", None) if ent is not None else None
            if not did:
                head = uid.split("_", 1)[0]
                if head in descs_map and uid.startswith(f"{head}_"):
                    did = head
                else:
                    did = next((d for d in descs_map if uid.startswith(f"{d}_")), None)
            if not did:
                continue
            if (old.get(uid) or {}).get("binary") != (new.get(uid) or {}).get("binary"):
                rebuild.add(did)
            else:
                repaint.add(did)
        for did in sorted(rebuild):
            await self._rebuild_entities(did)
        for did in sorted(repaint - rebuild):
            self._notify(did, "display", None)
        return len(rebuild | repaint)

    def _build_device_delta_items(
        self, dids: Sequence[str], state_only: set[str] | frozenset[str] = frozenset()
    ) -> list[dict[str, Any]]:
        hub_dev = self.hub.device
        live_map = {d: True for d in dids if hub_dev(d) is not None and d not in self.excluded}
        live = list(live_map)
        routes = self._routes_batch(live) if live else {}
        transports = self._router_transports() if live else []
        need_full = [d for d in live if d not in state_only]
        manual_keys = {k.upper() for k in (self.option("ble_bindkeys") or {})} if need_full else set()
        dev_reg, area_reg = self._reg_lookups() if need_full else (None, None)
        ent_reg = self._ent_reg_lookup() if live else None
        home_overrides = self._home_overrides() if need_full else None
        room_homes = self._home_lookup_maps(overrides=home_overrides) if len(need_full) > 1 else None
        items: list[dict[str, Any]] = []
        for did in dids:
            if did not in live_map:
                items.append({"did": did, "removed": True})
            elif did in state_only:
                items.append(
                    self.device_state_payload(
                        did,
                        _route=routes.get(did),
                        _transports=transports,
                        _ent_reg=ent_reg,
                    )
                )
            else:
                items.append(
                    self.device_payload(
                        did,
                        _route=routes.get(did),
                        _transports=transports,
                        _manual_keys=manual_keys,
                        _dev_reg=dev_reg,
                        _area_reg=area_reg,
                        _ent_reg=ent_reg,
                        _home_overrides=home_overrides,
                        _room_homes=room_homes,
                    )
                )
        return items

    def _push_devices_delta_or_full(self, affected_dids: Iterable[str]) -> None:
        ordered = sorted(dict.fromkeys(affected_dids))
        if not ordered:
            return
        if len(ordered) <= 64:
            items = self._build_device_delta_items(ordered)
            base_rev, rev = self.bump_devices_rev()
            self.panel_push("devices_delta", {"items": items, "base_rev": base_rev, "rev": rev})
        else:
            self.panel_push("devices", self.devices_payload())

    # ---- Refresh spec

    async def async_refresh_spec(self, dids: list[str] | None = None) -> dict[str, Any]:
        """Re-fetch the spec (and its translations) for some or all devices, then rebuild their
        entities. Keys are spec iids, so unique ids stay the same; entities whose element left
        the spec are removed from the entity registry."""
        loader = getattr(self.hub, "specs", None)
        try:
            await sa.async_reload_spec_patches(loader)       # reload edited patch files on refresh
        except Exception as e:
            _LOG.warning("spec patches could not be reloaded: %s", type(e).__name__)
        targets = [d for d in (dids or list(self.hub.devices)) if self.hub.device(d) is not None
                   and d not in self.excluded]
        mgr = getattr(self, "manager", None)
        trim_mgr = getattr(mgr, "trim_caches", None)
        if callable(trim_mgr):
            trim_mgr(panel_active=False)
        done_urns: dict[str, Any] = {}
        failed: list[str] = []
        affected: list[str] = []
        rebuilt = 0
        entities = 0
        for did in targets:
            info = self.hub.device(did)
            urn = info.urn or getattr(self.hub.spec_for(did), "type", "")
            try:
                if urn not in done_urns:
                    if urn and hasattr(loader, "refresh"):
                        done_urns[urn] = await loader.refresh(urn)
                    elif urn and hasattr(loader, "forget"):
                        await loader.forget(urn)
                        done_urns[urn] = await loader.get(urn)
                    else:
                        done_urns[urn] = None
                spec = done_urns[urn]
            except Exception as e:
                _LOG.warning("spec refresh failed for one device: %s", type(e).__name__)
                failed.append(did)
                continue
            if spec is not None:
                self.hub.set_spec(did, spec)
            entities += await self._rebuild_entities(did)
            rebuilt += 1
            affected.append(did)
        if affected and self._has_panel_subs():
            self._push_devices_delta_or_full(affected)
        return {"devices": rebuilt, "entities": entities, "failed": failed, "specs": len(done_urns)}

    async def async_apply_customizes(self, rules: dict[str, Any]) -> int:
        """Apply user per-model customizes rules live and rebuild matching devices."""
        import fnmatch

        from unihome.core.customizes.store import get_user_customizes, set_user_customizes

        old_rules = get_user_customizes() or {}
        affected_models = {str(k).partition(":")[0] for k in old_rules} | {str(k).partition(":")[0] for k in rules}
        set_user_customizes(rules)
        for tr in getattr(getattr(self, "stack", None), "transports", None) or ():
            refresh_hints = getattr(tr, "async_refresh_model_hints", None)
            if callable(refresh_hints):
                with contextlib.suppress(Exception):
                    await refresh_hints()
        mgr = getattr(self, "manager", None)
        trim_mgr = getattr(mgr, "trim_caches", None)
        if callable(trim_mgr):
            trim_mgr(panel_active=False)
        rebuilt = 0
        affected: list[str] = []
        if affected_models:
            for did in list(self.hub.devices):
                if did in self.excluded:
                    continue
                info = self.hub.device(did)
                model = getattr(info, "model", "") or ""
                if info is not None and (
                    model in affected_models
                    or any(
                        any(ch in m for ch in "*?[") and fnmatch.fnmatchcase(model, m)
                        for m in affected_models
                    )
                ):
                    await self._rebuild_entities(did)
                    rebuilt += 1
                    affected.append(did)
        if affected and self._has_panel_subs():
            self._push_devices_delta_or_full(affected)
        return rebuilt

    async def _rebuild_entities(self, did: str) -> int:
        old = {d.key: sa.kind_str(d.platform) for d in self.manager.descs.get(did, ())}
        for ent in self.manager.forget(did):
            remove = getattr(ent, "async_remove", None)
            if callable(remove):
                try:
                    await remove(force_remove=True)
                except Exception:
                    _LOG.debug("entity removal during spec refresh failed")
        n = await self.manager.async_add_device(did)
        new = {d.key for d in self.manager.descs.get(did, ())}
        gone = {k: p for k, p in old.items() if k not in new}
        if gone:
            self._forget_registry(did, gone)
        return n

    def _forget_registry(self, did: str, keys: dict[str, str]) -> None:
        try:
            from homeassistant.helpers import entity_registry as er
        except ImportError:
            return
        reg = er.async_get(self.hass)
        for key, platform in keys.items():
            eid = reg.async_get_entity_id(platform, DOMAIN, f"{did}_{key}")
            if eid:
                reg.async_remove(eid)

    # ------------------------------------------------------------ import filters

    def load_filters(self, sync: bool = True) -> dict[str, Any]:
        """Read ``filters`` from the entry options and recompute the excluded set."""
        self.filters = flt.stored(self.entry.options)
        self._compiled_filters_src = self.filters
        self._compiled_filters = _compile_filter_obj(self.filters)
        self.excluded = set(self.hub.devices) - flt.included(self.hub.devices.values(), self.filters)
        if sync:
            self._sync_exclusions_soon()
        return self.filters

    def _sync_exclusions_soon(self) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._spawn(self._async_sync_transport_exclusions())

    async def _async_sync_transport_exclusions(self) -> None:
        excluded = set(self.excluded)
        for _name, t in self._router_transports():
            fn = getattr(t, "set_excluded", None)
            if callable(fn):
                try:
                    await sa.maybe_await(fn(excluded))
                except Exception:
                    _LOG.debug("transport %s set_excluded failed", _name)

    def _judge(self, did: str) -> bool:
        """True when the filters drop ``did`` (keeps :attr:`excluded` in step)."""
        info = self.hub.device(did)
        if info is None:
            return False
        cf = getattr(self, "_compiled_filters", None)
        if cf is None or getattr(self, "_compiled_filters_src", None) is not self.filters:
            self._compiled_filters_src = self.filters
            cf = self._compiled_filters = _compile_filter_obj(self.filters)
        matches_fn = getattr(cf, "matches", None)
        if callable(matches_fn):
            passed = bool(matches_fn(info))
        elif callable(cf):
            passed = bool(cf(info))
        else:
            passed = did in flt.included([info], self.filters)
        out = not passed
        if out:
            self.excluded.add(did)
        else:
            self.excluded.discard(did)
        return out

    async def async_apply_filters(self) -> dict[str, int]:
        """Apply changed filters live: drop newly excluded devices, add newly included ones."""
        before = set(self.excluded)
        self.load_filters(sync=False)
        await self._async_sync_transport_exclusions()
        newly_excluded = sorted(self.excluded - before)
        dropped = 0
        for did in newly_excluded:
            dropped += await self.async_drop_device(did)
        newly_included = [
            did for did in sorted(before - self.excluded) if self.hub.device(did) is not None
        ]
        added = 0
        for did in newly_included:
            await self.async_add_device(did)
            added += 1
        if self._has_panel_subs() and (dropped or added or before != self.excluded):
            affected = [*newly_excluded, *newly_included]
            if affected:
                self._push_devices_delta_or_full(affected)
            else:
                self.panel_push("devices", self.devices_payload())
            rows = self.transport_rows()
            self.panel_push("status", {
                "counts": self.counts(),
                "transports": rows,
                "hubs": self.hubs_payload(rows),
                "excluded": len(self.excluded),
            })
        return {"dropped": dropped, "added": added, "excluded": len(self.excluded)}

    async def async_drop_device(self, did: str) -> int:
        """Remove the HA device and entities of an excluded device. The hub keeps it."""
        from homeassistant.helpers import device_registry as dr

        n = 0
        for ent in self.manager.forget(did):
            n += 1
            remove = getattr(ent, "async_remove", None)
            try:
                if callable(remove):
                    await remove(force_remove=True)
            except Exception:
                _LOG.debug("entity removal failed for one excluded device")
        self._refreshed.discard(did)
        self._refreshing.discard(did)
        self._refresh_failed_at.pop(did, None)
        heavy_read_at = getattr(self, "_heavy_read_at", None)
        if heavy_read_at:
            for hk in [hk for hk in heavy_read_at if hk[0] == did]:
                del heavy_read_at[hk]
        poll_backoff = getattr(self, "_poll_backoff", None)
        if poll_backoff is not None:
            poll_backoff.pop(did, None)
        fast_bo = getattr(self, "_fast_occ_backoff", None)
        if fast_bo is not None:
            fast_bo.pop(did, None)
        healer = getattr(self, "_mesh_self_healer", None)
        forget_fn = getattr(healer, "forget_device", None) if healer is not None else None
        if callable(forget_fn):
            info = self.hub.device(did)
            forget_fn(did=did, mac=str(getattr(info, "mac", "") or ""))
        dirty = getattr(self, "_dirty", None)
        if dirty is not None:
            dirty.discard(did)
        state_only = getattr(self, "_dirty_state_only", None)
        if state_only is not None:
            state_only.discard(did)
        last_seen = getattr(self, "last_seen", None)
        if last_seen is not None:
            last_seen.pop(did, None)
        pending_pins = getattr(self, "pending_pins", None)
        if pending_pins is not None:
            pending_pins.pop(did, None)
        listeners = getattr(self, "_listeners", None)
        if listeners is not None and not listeners.get(did):
            listeners.pop(did, None)
        ent_listeners = getattr(self, "_ent_listeners", None)
        if ent_listeners is not None:
            ent_listeners.pop(did, None)
        ent_prop_idx = getattr(self, "_ent_prop_idx", None)
        if ent_prop_idx is not None:
            ent_prop_idx.pop(did, None)
        pprops = getattr(self, "_pending_props", None)
        if pprops:
            pprops.pop(did, None)
        cloud_stat_specs = getattr(self, "_cloud_stat_specs", None)
        if cloud_stat_specs is not None:
            cloud_stat_specs.pop(did, None)
        cloud_stats = getattr(self, "_cloud_stats", None)
        if cloud_stats is not None:
            cloud_stats.pop(did, None)
        meter_at = getattr(self, "_meter_poll_at", None)
        if meter_at is not None:
            meter_at.pop(did, None)
        unpushed_at = getattr(self, "_unpushed_poll_at", None)
        if unpushed_at is not None:
            unpushed_at.pop(did, None)
        catchup_at = getattr(self, "_catchup_poll_at", None)
        if catchup_at is not None:
            catchup_at.pop(did, None)
        er_handles = getattr(self, "_enable_refresh_handles", None)
        if er_handles is not None:
            handle = er_handles.pop(did, None)
            if handle is not None:
                handle.cancel()
        reads = getattr(getattr(self, "supervisor", None), "reads", None)
        forget_reads = getattr(reads, "forget", None)
        if callable(forget_reads):
            forget_reads(did)
        forget = getattr(getattr(self.stack, "router", None), "forget_device", None)
        if callable(forget):
            forget(did)
        dev_reg_sig = getattr(self, "_dev_reg_sig", None)
        if dev_reg_sig is not None:
            dev_reg_sig.pop(did, None)
        dev_reg = dr.async_get(self.hass)
        dev = self._lookup_ha_device(dev_reg, did)
        if dev is not None:
            rm = getattr(dev_reg, "async_remove_device", None)
            if callable(rm):
                rm(dev.id)
            self._invalidate_reg_cache()
            n = max(n, 1)
        return n

    async def async_add_device(self, did: str, *, force_retry: bool = False) -> int:
        """Device registry entry (room -> area), its entities, one initial read."""
        info = self.hub.device(did)
        if info is None:
            return 0
        if self._judge(did):
            if did in self.manager.descs:     # drop entities when filters exclude an active device
                await self.async_drop_device(did)
            return 0
        self.async_register_device(info)
        n = await self.manager.async_add_device(did)
        if (
            did not in self._refreshed
            and did not in self._refreshing
            and self.hub.spec_for(did) is not None
            and (force_retry or time.monotonic() - self._refresh_failed_at.get(did, -999.0) >= 10.0)
        ):
            self._refreshing.add(did)
            self._spawn(self._initial_refresh(did))
        if (
            not force_retry
            and getattr(self, "entry", None) is not None
            and self.option("auto_enable_switch_flex_mode", False)
            and did not in (self._flex_applied or ())
        ):
            self.schedule_switch_flex_mode([did])
        if (
            not force_retry
            and getattr(self, "entry", None) is not None
            and self.option("auto_assign_ble_mesh_room", True)
            and not room_of(info)
        ):
            from .core.proximity_room import is_ble_or_mesh_device

            if is_ble_or_mesh_device(info):
                self.schedule_ble_mesh_room_assign([did], delay_s=6.0)
        return n

    @staticmethod
    def _is_diagnostic_text_desc(desc: Any) -> bool:
        if sa.kind_str(getattr(desc, "platform", "")) != "text":
            return False
        opts = getattr(desc, "options", None) or {}
        if opts.get("entity_category") == "diagnostic" or opts.get("diagnostic"):
            return True
        cat = getattr(desc, "entity_category", None)
        return cat is not None and str(getattr(cat, "value", cat)).lower() == "diagnostic"

    def _active_refresh_keys(self, did: str, keys: list[Any]) -> list[Any]:
        """Filter initial/periodic refresh keys to active (non-disabled) entity props,
        throttling heavy router/diagnostic text properties once cached."""
        if not keys:
            return keys
        mgr = getattr(self, "manager", None)
        descs = (getattr(mgr, "descs", None) or {}).get(did)
        diag_text_props: set[tuple[int, int]] = set()
        if descs:
            reg = self._ent_reg_lookup()
            resolve_state = getattr(mgr, "resolved_entity_state", None)
            wanted: set[tuple[int, int]] = set()
            for d in descs:
                props = getattr(d, "props", None)
                if not props:
                    continue
                is_diag_text = self._is_diagnostic_text_desc(d)
                d_refs = [(int(ref.siid), int(ref.piid)) for ref in props.values()]
                if is_diag_text:
                    diag_text_props.update(d_refs)
                opts = getattr(d, "options", None) or {}
                platform = "sensor" if opts.get("binary_text") else sa.kind_str(d.platform)
                if callable(resolve_state):
                    _eid, is_disabled = resolve_state(did, d, platform, reg)
                else:
                    is_disabled = bool(getattr(d, "disabled", False))
                    if reg is not None:
                        try:
                            eid = reg.async_get_entity_id(platform, DOMAIN, f"{did}_{d.key}")
                            re_entry = reg.async_get(eid) if eid else None
                            if re_entry is not None:
                                is_disabled = getattr(re_entry, "disabled_by", None) is not None
                        except Exception:
                            pass
                if is_disabled:
                    continue
                wanted.update(d_refs)
            filtered = [k for k in keys if (k.siid, k.piid) in wanted] or list(keys)
        else:
            filtered = list(keys)

        hub = getattr(self, "hub", None)
        device_fn = getattr(hub, "device", None)
        info = device_fn(did) if callable(device_fn) else None
        model = str(getattr(info, "model", "") or "").lower()
        heavy_props: set[tuple[int, int]] = set(diag_text_props)
        if ".router." in model:
            heavy_props.update(_ROUTER_HEAVY_PROPS)
        if not heavy_props:
            return filtered

        cached_fn = getattr(hub, "cached", None)
        heavy_read_at = getattr(self, "_heavy_read_at", None)
        if heavy_read_at is None:
            heavy_read_at = self._heavy_read_at = {}
        now = time.monotonic()
        out: list[Any] = []
        for k in filtered:
            pair = (int(k.siid), int(k.piid))
            if pair in heavy_props:
                pv = cached_fn(k) if callable(cached_fn) else None
                hkey = (did, pair[0], pair[1])
                last_at = heavy_read_at.get(hkey)
                if (
                    pv is not None
                    and getattr(pv, "code", -1) == 0
                    and last_at is not None
                    and (now - last_at) < HEAVY_PROP_TTL_S
                ):
                    continue
                heavy_read_at[hkey] = now
            out.append(k)
        return out

    _LOCAL_BOOT_WAIT_WINDOW_S = 10.0
    _NON_XIAOMI_LOCAL_PREFIXES = (
        "haier:", "gree:", "midea:", "daikin:", "broadlink:", "tuya:", "homeconnect:",
        "tplink:", "shelly:", "yeelight:", "wiz:", "hue:", "sgcc:", "csg:", "esphome:",
    )

    def _has_pending_local_boot(self, did: str) -> bool:
        started_at = getattr(self, "_started_at", 0.0)
        if started_at <= 0.0 or (time.monotonic() - started_at) >= self._LOCAL_BOOT_WAIT_WINDOW_S:
            return False
        router = getattr(getattr(self, "stack", None), "router", None)
        transports = getattr(router, "transports", None)
        if not transports:
            return False
        local_kinds = ("miio_lan", "central_mips", "gateway_root", "xiaomihub")
        for t in transports:
            if sa.kind_str(getattr(t, "kind", "")) not in local_kinds:
                continue
            can_reach = getattr(t, "can_reach", None)
            if callable(can_reach):
                with contextlib.suppress(Exception):
                    if can_reach(did):
                        return False
        is_non_xiaomi = did.startswith(self._NON_XIAOMI_LOCAL_PREFIXES)
        for t in transports:
            kind = sa.kind_str(getattr(t, "kind", ""))
            if getattr(t, "_stopping", False) or getattr(t, "_stopped", False):
                continue
            if kind == "miio_lan":
                devs = getattr(t, "_devs", None)
                dev = devs.get(did) if isinstance(devs, Mapping) else None
                if dev is None:
                    children = getattr(t, "_children", None)
                    child = children.get(did) if isinstance(children, Mapping) else None
                    parent_did = getattr(child, "parent_did", None) if child is not None else None
                    if parent_did and isinstance(devs, Mapping):
                        dev = devs.get(parent_did)
                if dev is not None and getattr(dev, "online", None) is None and getattr(dev, "last_seen", 0.0) == 0.0:
                    return True
                if dev is None and not is_non_xiaomi and did not in (getattr(t, "_excluded", None) or ()):
                    info_fn = getattr(getattr(self, "hub", None), "device", None)
                    info = info_fn(did) if callable(info_fn) else None
                    if info is not None and getattr(info, "ip", None) and getattr(info, "token", None):
                        return True
            elif kind in ("central_mips", "gateway_root", "xiaomihub") and not is_non_xiaomi:
                if getattr(t, "connected", True) is False:
                    return True
        return False

    async def _await_local_boot_ready(self, did: str, timeout: float = 2.5) -> None:
        if timeout <= 0.0 or not self._has_pending_local_boot(did):
            return
        deadline = time.monotonic() + timeout
        while not getattr(self, "_stopped", False):
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break
            ev = getattr(self, "_local_ready_ev", None)
            if ev is None or ev.is_set():
                ev = asyncio.Event()
                self._local_ready_ev = ev
            if not self._has_pending_local_boot(did) or getattr(self, "_stopped", False):
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(ev.wait(), timeout=min(0.25, remaining))

    async def _initial_refresh(self, did: str) -> None:
        if _is_sleepy_or_passive_device(self.hub, did):
            self._refreshing.discard(did)
            self._refreshed.add(did)
            self._notify(did, "prop", None)
            return
        ok = False
        try:
            await self._async_ensure_seeds()
            await self._await_local_boot_ready(did)
            async with self._init_sem:
                res = await self.hub.refresh(did)
            if any(getattr(pv, "code", -1) == 0 for pv in res or ()):
                ok = True
                self._refreshed.add(did)
                self._refresh_failed_at.pop(did, None)
                self.supervisor.reads.mark_read(did)    # a path coming up right after skips it
        except Exception as e:
            _LOG.debug("initial read of %s failed: %s", did, type(e).__name__)
        finally:
            self._refreshing.discard(did)
            if not ok:
                self._refreshed.discard(did)
                self._refresh_failed_at[did] = time.monotonic()
        self._notify(did, "prop", None)

    # ------------------------------------------------------------ bus input

    @callback
    def _on_prop(self, pv: Any) -> None:
        if self._stopped:
            return
        key = getattr(pv, "key", None)
        if key is None or getattr(pv, "code", 0) != 0 or key.did in self.excluded:
            return
        did = key.did
        if self._poll_backoff:
            self._poll_backoff.pop(did, None)
        self.supervisor.reads.note_push(did)
        self.last_seen[did] = time.time()
        # call_soon: the core Hub may be subscribed after us; let it store first
        pprops = self._pending_props
        if pprops is None:
            pprops = self._pending_props = {}
        pair = (key.siid, key.piid)
        cur = pprops.get(did)
        if cur is None:
            pprops[did] = pair
        elif type(cur) is list:
            if pair not in cur:
                cur.append(pair)
        elif cur != pair:
            pprops[did] = [cur, pair]
        if not self._prop_notify_scheduled:
            self._prop_notify_scheduled = True
            self.hass.loop.call_soon(self._drain_prop_notifies)

    @callback
    def _drain_prop_notifies(self) -> None:
        self._prop_notify_scheduled = False
        pprops = getattr(self, "_pending_props", None)
        if not pprops:
            return
        if self._stopped:
            pprops.clear()
            return
        if len(pprops) == 1:
            did, val = pprops.popitem()
            if type(val) is list:
                self._notify_props_batch(did, val)
            else:
                self._notify(did, "prop", val)
            return
        items = list(pprops.items())
        pprops.clear()
        for did, val in items:
            if type(val) is list:
                self._notify_props_batch(did, val)
            else:
                self._notify(did, "prop", val)

    @callback
    def _on_event(self, ev: Any) -> None:
        if getattr(self, "_stopped", False):
            return
        did = getattr(ev, "did", None)
        if did is None or did in self.excluded or not self.supervisor.events.admit(ev):
            return
        self.supervisor.reads.note_push(did)
        self.last_seen[did] = time.time()
        self._notify(did, "event", ev)

    @callback
    def _on_avail(self, payload: Any) -> None:
        if getattr(self, "_stopped", False):
            return
        try:
            did = payload[0]
        except (TypeError, IndexError):
            return
        if did in self.excluded:
            return
        online = len(payload) > 1 and payload[1] is True
        if online:
            local_ev = getattr(self, "_local_ready_ev", None)
            if local_ev is not None:
                local_ev.set()
            poll_backoff = getattr(self, "_poll_backoff", None)
            if poll_backoff is not None:
                poll_backoff.pop(did, None)
            if did in self.pending_pins:
                self.hass.loop.call_soon(self._retry_pin, did)
            if (
                did not in self._refreshed
                and did not in self._refreshing
                and self.hub.spec_for(did) is not None
            ):
                self._refreshing.add(did)
                self._spawn(self._initial_refresh(did))
            else:
                src = payload[2] if len(payload) > 2 else getattr(payload, "source", None)
                if (
                    sa.kind_str(src) in ("miio_lan", "central_mips", "gateway_root", "xiaomihub")
                    and self.supervisor.reads.has_only_cloud_state(did)
                ):
                    self.supervisor.reads.last_read.pop(did, None)
                    self.supervisor.reads.boot_read.pop(did, None)
                    self.supervisor.reads.request([did], delay=0.1)
        self.supervisor.wake()
        self.hass.loop.call_soon(self._notify, did, "avail", None)

    @callback
    def _on_devices_refresh(self, payload: Any) -> None:
        if getattr(self, "_stopped", False) or not isinstance(payload, tuple) or len(payload) < 2:
            return
        _source, infos = payload[0], payload[1]
        self.supervisor.wake()
        now = time.monotonic()
        for info in infos or ():
            did = getattr(info, "did", None)
            if (
                did
                and did not in self._refreshed
                and did not in self._refreshing
                and did not in self.excluded
                and self.hub.spec_for(did) is not None
                and now - self._refresh_failed_at.get(did, -999.0) >= 10.0
            ):
                self._refreshing.add(did)
                self._spawn(self._initial_refresh(did))

    @callback
    def _on_device(self, info: Any, is_new: bool) -> None:
        if getattr(self, "_stopped", False):
            return
        # Excluded devices are neither added nor pushed entity updates.
        self.supervisor.wake()
        if info.did in self.pending_pins:
            self.hass.loop.call_soon(self._retry_pin, info.did)
        if getattr(self, "_initial_sync_done", True):
            self._spawn(self.async_add_device(info.did))
        if (
            self.account is not None
            and not self._product_names_warming
            and getattr(info, "model", None)
        ):
            m_str = str(info.model).strip()
            known_models = getattr(self, "_known_catalog_models", None)
            if (
                m_str
                and m_str not in self._product_names
                and not (known_models and m_str in known_models)
            ):
                from unihome.core.customizes.product_names import (
                    _use_rodata_product_names,
                    is_queryable_miot_model,
                    load_product_names,
                    product_name as _pname,
                )

                if is_queryable_miot_model(m_str):
                    if _use_rodata_product_names():
                        hit = _pname(m_str, lang="zh", allow_io=True)
                    else:
                        allow_io = self._allow_product_names_io()
                        zh_map = load_product_names(allow_io=allow_io)[0]
                        hit = zh_map.get(m_str, "")
                    if hit:
                        if known_models is None:
                            known_models = self._known_catalog_models = set()
                        known_models.add(m_str)
                    else:
                        self._spawn(self._async_warm_product_names())
        self._notify(info.did, "device", None)

    def subscribe(self, did: str, cb: DeviceCb) -> Callable[[], None]:
        self._listeners[did] = (*self._listeners.get(did, ()), cb)
        return _DidUnsub(self._listeners, did, cb)

    def _subscribe_entity(self, ent: Any) -> Callable[[], None]:
        ent_listeners = getattr(self, "_ent_listeners", None)
        if ent_listeners is None:
            ent_listeners = self._ent_listeners = {}
        did = ent.did
        ent_listeners[did] = (*ent_listeners.get(did, ()), ent)
        ent_prop_idx = getattr(self, "_ent_prop_idx", None)
        if ent_prop_idx is None:
            ent_prop_idx = self._ent_prop_idx = {}
        entry = ent_prop_idx.get(did)
        prop_map, wild = entry if entry is not None else ({}, ())
        refs = getattr(ent, "_refs", None) if type(ent)._on_push is _BASE_ENTITY_ON_PUSH else None
        if refs is not None:
            for ref in refs:
                cur_b = prop_map.get(ref)
                prop_map[ref] = (*cur_b, ent) if cur_b else (ent,)
        else:
            wild = (*wild, ent)
        ent_prop_idx[did] = (prop_map, wild)
        return _EntUnsub(ent_listeners, ent, ent_prop_idx)

    def _notify_props_batch(self, did: str, pairs: Iterable[Any]) -> None:
        if self._stopped or did in self.excluded:
            return
        pair_list = pairs if isinstance(pairs, (list, tuple)) else list(pairs)
        if not pair_list:
            return
        if len(pair_list) == 1 or "_notify" in getattr(self, "__dict__", {}):
            for pair in pair_list:
                self._notify(did, "prop", pair)
            return
        ent_listeners = self._ent_listeners
        ent_prop_idx = getattr(self, "_ent_prop_idx", None)
        idx_entry = ent_prop_idx.get(did) if ent_prop_idx is not None else None
        if idx_entry is not None:
            prop_map, wild = idx_entry
            if prop_map:
                seen_base: set[int] = set()
                for pair in pair_list:
                    for ent in prop_map.get(pair, ()):
                        eid = id(ent)
                        if eid not in seen_base:
                            seen_base.add(eid)
                            try:
                                ent._on_push("prop", pair)
                            except Exception:
                                _LOG.exception("entity update failed for %s", did)
            if wild:
                for ent in wild:
                    for pair in pair_list:
                        try:
                            ent._on_push("prop", pair)
                        except Exception:
                            _LOG.exception("entity update failed for %s", did)
        elif ent_listeners:
            ecbs = ent_listeners.get(did)
            if ecbs:
                for ent in ecbs:
                    if type(ent)._on_push is _BASE_ENTITY_ON_PUSH:
                        refs = ent._refs
                        matched = next((p for p in pair_list if p in refs), None)
                        if matched is not None:
                            try:
                                ent._on_push("prop", matched)
                            except Exception:
                                _LOG.exception("entity update failed for %s", did)
                    else:
                        for pair in pair_list:
                            try:
                                ent._on_push("prop", pair)
                            except Exception:
                                _LOG.exception("entity update failed for %s", did)
        cbs = self._listeners.get(did)
        if cbs:
            for pair in pair_list:
                for cb in cbs:
                    try:
                        cb("prop", pair)
                    except Exception:
                        _LOG.exception("entity update failed for %s", did)
        if self.hass is not None and not getattr(self.hass, "is_stopping", False):
            sig = f"{DOMAIN}_push_{did}"
            for pair in pair_list:
                with contextlib.suppress(Exception):
                    async_dispatcher_send(self.hass, sig, "prop", pair)
        if self._panel_subs:
            state_only = getattr(self, "_dirty_state_only", None)
            if did not in self._dirty and state_only is not None:
                state_only.add(did)
            self._dirty.add(did)
            if self._flush_handle is None:
                self._flush_handle = self.hass.loop.call_later(PUSH_COALESCE_S, self._flush_panel)

    def _notify(self, did: str, kind: str, payload: Any) -> None:
        if self._stopped or did in self.excluded:
            return
        ent_listeners = self._ent_listeners
        is_prop = kind == "prop" and payload is not None
        ent_prop_idx = getattr(self, "_ent_prop_idx", None)
        idx_entry = ent_prop_idx.get(did) if (is_prop and ent_prop_idx is not None) else None
        if idx_entry is not None:
            prop_map, wild = idx_entry
            for ent in prop_map.get(payload, ()):
                try:
                    ent._on_push(kind, payload)
                except Exception:
                    _LOG.exception("entity update failed for %s", did)
            if wild:
                for ent in wild:
                    try:
                        ent._on_push(kind, payload)
                    except Exception:
                        _LOG.exception("entity update failed for %s", did)
        elif ent_listeners:
            ecbs = ent_listeners.get(did)
            if ecbs:
                if len(ecbs) == 1:
                    ent = ecbs[0]
                    if not (is_prop and type(ent)._on_push is _BASE_ENTITY_ON_PUSH and payload not in ent._refs):
                        try:
                            ent._on_push(kind, payload)
                        except Exception:
                            _LOG.exception("entity update failed for %s", did)
                elif is_prop:
                    for ent in ecbs:
                        if type(ent)._on_push is _BASE_ENTITY_ON_PUSH and payload not in ent._refs:
                            continue
                        try:
                            ent._on_push(kind, payload)
                        except Exception:
                            _LOG.exception("entity update failed for %s", did)
                else:
                    for ent in ecbs:
                        try:
                            ent._on_push(kind, payload)
                        except Exception:
                            _LOG.exception("entity update failed for %s", did)
        cbs = self._listeners.get(did)
        if cbs:
            for cb in cbs:
                try:
                    cb(kind, payload)
                except Exception:
                    _LOG.exception("entity update failed for %s", did)
        if (
            kind in ("event", "prop")
            and self.hass is not None
            and not getattr(self.hass, "is_stopping", False)
        ):
            with contextlib.suppress(Exception):
                async_dispatcher_send(self.hass, f"{DOMAIN}_push_{did}", kind, payload)
        if self._panel_subs:
            state_only = getattr(self, "_dirty_state_only", None)
            if kind in ("prop", "avail", "route", "event", "cloud_stat"):
                if did not in self._dirty and state_only is not None:
                    state_only.add(did)
            elif state_only is not None:
                state_only.discard(did)
            self._dirty.add(did)
            if self._flush_handle is None:
                self._flush_handle = self.hass.loop.call_later(PUSH_COALESCE_S, self._flush_panel)

    # ---------------------------------------------------------------- panel

    def _flush_shared_logs(self) -> None:
        self._shared_log_handle = None
        pending = getattr(self, "_shared_log_pending", None)
        if not pending or getattr(self, "_stopped", False) or not self._panel_subs:
            if pending is not None:
                pending.clear()
            return
        while pending and not getattr(self, "_stopped", False) and self._panel_subs:
            self.panel_push("log", pending.popleft())

    def _on_shared_log_row(self, row: dict[str, Any]) -> None:
        if getattr(self, "_stopped", False) or not self._panel_subs:
            return
        if self._shared_log_handle is None:
            self.panel_push("log", row)
            loop = getattr(self.hass, "loop", None)
            if not getattr(self, "_stopped", False) and self._panel_subs and loop is not None:
                self._shared_log_handle = loop.call_later(PUSH_COALESCE_S, self._flush_shared_logs)
            return
        pending = self._shared_log_pending
        if pending is None:
            pending = self._shared_log_pending = collections.deque(maxlen=128)
        pending.append(row)

    def _shared_log_listener(self, row: dict[str, Any]) -> None:
        if getattr(self, "_stopped", False) or not self._panel_subs:
            return
        loop = getattr(self.hass, "loop", None)
        if loop is not None:
            try:
                if asyncio.get_running_loop() is loop:
                    self._on_shared_log_row(row)
                    return
            except RuntimeError:
                pass
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._on_shared_log_row, row)
            return
        self.panel_push("log", row)

    def panel_subscribe(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Push ``{event, data}`` messages (docs/ui.md, ``unihome/subscribe``) to ``cb``."""
        closed = False

        def safe_cb(payload: dict[str, Any]) -> None:
            if closed:
                return
            try:
                cb(payload)
            except Exception:
                _LOG.debug("panel subscriber callback failed", exc_info=True)

        self._panel_subs.append(safe_cb)
        loop = getattr(self.hass, "loop", None)
        if self._shared_log_pending is None:
            self._shared_log_pending = collections.deque(maxlen=128)
        if self._shared_log_cb is None:
            self._shared_log_cb = self._shared_log_listener
        if self._shared_log_cb not in self.logs.listeners:
            self.logs.listeners.append(self._shared_log_cb)
        if self._sample_handle is None and not getattr(self, "_stopped", False) and self._panel_subs and loop is not None:
            self._sample_handle = loop.call_later(SAMPLE_S, self._sample)

        def _unsub() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            if safe_cb in self._panel_subs:
                self._panel_subs.remove(safe_cb)
            if not self._panel_subs:
                if self._shared_log_handle is not None:
                    self._shared_log_handle.cancel()
                    self._shared_log_handle = None
                if self._shared_log_pending is not None:
                    self._shared_log_pending.clear()
                    self._shared_log_pending = None
                if self._shared_log_cb is not None and self._shared_log_cb in self.logs.listeners:
                    self.logs.listeners.remove(self._shared_log_cb)
                self._shared_log_cb = None
                if self._sample_handle is not None:
                    self._sample_handle.cancel()
                    self._sample_handle = None
                if self._flush_handle is not None:
                    self._flush_handle.cancel()
                    self._flush_handle = None
                if getattr(self, "_health_handle", None) is not None:
                    self._health_handle.cancel()
                    self._health_handle = None
                self._dirty.clear()
                state_only = getattr(self, "_dirty_state_only", None)
                if state_only is not None:
                    state_only.clear()

        return _unsub

    def bump_devices_rev(self) -> tuple[int, int]:
        """Advance and return ``(base_rev, rev)`` for versioned panel device deltas."""
        cur = int(getattr(self, "_devices_rev", 1) or 1)
        nxt = cur + 1
        self._devices_rev = nxt
        return cur, nxt

    def panel_push(self, event: str, data: Any) -> None:
        if not self._panel_subs:
            return
        msg = {"event": event, "data": data}
        for cb in tuple(self._panel_subs):
            try:
                cb(msg)
            except Exception:
                _LOG.debug("panel push failed")

    @callback
    def _flush_panel(self) -> None:
        self._flush_handle = None
        state_only_cur = getattr(self, "_dirty_state_only", None)
        if getattr(self, "_stopped", False):
            self._dirty.clear()
            if state_only_cur is not None:
                state_only_cur.clear()
            return
        dids, self._dirty = self._dirty, set()
        if state_only_cur is not None:
            state_only = state_only_cur
            self._dirty_state_only = set()
        else:
            state_only = set()
        if not dids or not self._panel_subs:
            return
        ordered = sorted(dids)
        items = self._build_device_delta_items(ordered, state_only)
        if len(items) == 1:
            self.panel_push("device", items[0])
        elif items:
            base_rev, rev = self.bump_devices_rev()
            self.panel_push("devices_delta", {"items": items, "base_rev": base_rev, "rev": rev})

    def sample_latency(self, rows: list[dict[str, Any]] | None = None) -> list[tuple[str, float]]:
        """Record one p50 sample per path; returns what was recorded."""
        out = []
        for row in (rows if rows is not None else self.transport_rows()):
            v = row.get("rtt_ms")
            if v is None:
                continue
            h = self.latency_history.setdefault(row["name"], collections.deque(maxlen=HISTORY))
            h.append(round(float(v), 2))
            out.append((row["name"], h[-1]))
        return out

    def _on_path_health(self, _t: Any) -> None:
        """A path's health changed (supervisor hook): Path Health gets a ``status`` push
        within ``PUSH_COALESCE_S`` instead of waiting for the next latency sample."""
        if getattr(self, "_stopped", False) or not self._panel_subs \
                or getattr(self, "_health_handle", None) is not None:
            return
        self._health_handle = self.hass.loop.call_later(PUSH_COALESCE_S, self._push_path_health)

    @callback
    def _push_path_health(self) -> None:
        self._health_handle = None
        if getattr(self, "_stopped", False) or not self._panel_subs:
            return
        self.panel_push("status", {"counts": self.counts(), "transports": self.transport_rows()})

    @callback
    def _sample(self) -> None:
        self._sample_handle = None
        if getattr(self, "_stopped", False) or not self._panel_subs:
            return
        rows = self.transport_rows()
        for name, v in self.sample_latency(rows):
            self.panel_push("latency", {"path": name, "p50_ms": v})
        self.panel_push("status", {"counts": self.counts(), "transports": rows})
        self._sample_handle = self.hass.loop.call_later(SAMPLE_S, self._sample)

    # ------------------------------------------------------------ panel data

    def _router_transports(self) -> list[tuple[str, Any]]:
        stack = getattr(self, "stack", None)
        if stack is None:
            return []
        router = getattr(stack, "router", None)
        name_of = getattr(router, "name_of", None)
        out = []
        for t in getattr(stack, "transports", None) or []:
            try:
                name = name_of(t) if callable(name_of) else sa.kind_str(t.kind)
            except Exception:
                name = sa.kind_str(t.kind)
            out.append((name, t))
        return out

    def counts(self) -> dict[str, int]:
        excluded = self.excluded
        if "available" in self.__dict__:
            devs = [d for d in self.hub.devices.values() if d.did not in excluded]
            online = sum(1 for d in devs if self.available(d.did))
            return {"devices": len(devs), "online": online, "offline": len(devs) - online,
                    "entities": len(self.manager.known)}
        total = 0
        online = 0
        for did, info in self.hub.devices.items():
            if did in excluded:
                continue
            total += 1
            if info.online is not False or did.startswith(("blt.", "proxy.")):
                online += 1
        return {"devices": total, "online": online, "offline": total - online,
                "entities": len(self.manager.known)}

    def transport_rows(self) -> list[dict[str, Any]]:
        """``status.transports``: one row per router path, plus decision rows for paths not built."""
        decisions = {r["kind"]: r for r in sa.health_rows(self.stack)}
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        excluded = self.excluded
        dids = [d for d in self.hub.devices if d not in excluded] if excluded else self.hub.devices
        router_trs = self._router_transports()
        prefix_counts: dict[str, int] = {}
        tr_prefixes: list[str] = []
        for _, tr in router_trs:
            iid = str(getattr(getattr(tr, "health", None), "instance_id", "") or "")
            pfx = iid.split(":", 1)[0].lower() if ":" in iid else ""
            if pfx in _BRAND_TRANSPORT_PREFIXES:
                prefix_counts[pfx] = prefix_counts.get(pfx, 0) + 1
                tr_prefixes.append(pfx)
            else:
                tr_prefixes.append("")
        prefix_idx: dict[str, int] = {}
        tr_by_row_name: dict[str, Any] = {}
        for (name, t), pfx in zip(router_trs, tr_prefixes):
            tr_by_row_name[name] = t
            kind = sa.kind_str(t.kind)
            seen.add(kind)
            h = getattr(t, "health", None)
            d = decisions.get(kind, {})
            if pfx:
                prefix_idx[pfx] = prefix_idx.get(pfx, 0) + 1
                label = f"{pfx}#{prefix_idx[pfx]}" if prefix_counts.get(pfx, 0) > 1 else pfx
            else:
                label = name
            try:
                can_reach = t.can_reach
                standby_fn = getattr(t, "is_standby_for", None)
                if callable(standby_fn):
                    n = sum(1 for did in dids if can_reach(did) and not standby_fn(did))
                else:
                    n = sum(1 for did in dids if can_reach(did))
                if n == 0 and hasattr(t, "watched"):
                    n = sum(1 for did in (t.watched or ()) if did not in excluded)
            except Exception:
                n = 0
            connected = bool(getattr(h, "connected", False))
            raw_state = str(getattr(h, "state", "") or "")
            if connected and raw_state in ("", "idle"):
                raw_state = "connected"
            rows.append({
                "name": name, "label": label, "kind": kind,
                "state": raw_state or ("connected" if connected else "idle"),
                "connected": connected,
                "rtt_ms": getattr(h, "rtt_ms_ewma", None),
                "errors": int(getattr(h, "errors", 0) or 0),
                "last_error": str(getattr(h, "last_error", "") or "")[:200],
                "last_error_type": str(getattr(h, "last_error_type", "") or "")[:80],
                "devices": n,
                "push": bool(getattr(t, "supports_push", False)),
                "host": _host_of(t),
                "channel": getattr(t, "channel", None),
                "enabled": d.get("enabled", True), "source": d.get("source", "auto"),
                "reason": d.get("reason", ""), "built": True,
            })
        for kind, d in decisions.items():
            if kind in seen:
                continue
            state = (
                "disabled"
                if d.get("enabled") is False and d.get("source") == "config"
                else (d.get("state") or "idle")
            )
            rows.append({"name": kind, "label": kind, "kind": kind,
                         "state": state,
                         "connected": False, "rtt_ms": None, "errors": 0,
                         "last_error": str(d.get("error") or "")[:200], "last_error_type": "", "devices": 0, "push": False,
                         "enabled": d.get("enabled"), "source": d.get("source"), "reason": d.get("reason", ""),
                         "built": False})
        if "ble" not in seen:
            ble = getattr(self.stack, "ble", None)
            if ble is not None:
                ble_src = getattr(self.stack, "ble_source", None)
                ble_frames = int((getattr(ble, "stats", None) or {}).get("frames", 0) or 0)
                esp_mgr = getattr(self, "esphome", None)
                esp_ble = bool(
                    esp_mgr is not None
                    and self.is_esphome_enabled()
                    and getattr(esp_mgr, "_ble_adv_callback", None) is not None
                    and any(
                        getattr(rt_n, "connected", False)
                        and int((getattr(rt_n, "device_info", None) or {}).get("bluetooth_proxy_feature_flags") or 0) > 0
                        for rt_n in (getattr(esp_mgr, "_nodes", None) or {}).values()
                    )
                )
                can_reach_ble = getattr(ble, "can_reach", None)
                ble_devs = 0
                for did in dids:
                    if (callable(can_reach_ble) and can_reach_ble(did)) or any(
                        sa.kind_str(s) == "ble" for s in self.hub.sources(did)
                    ):
                        ble_devs += 1
                if getattr(ble_src, "active", False) or esp_ble or ble_frames > 0 or ble_devs > 0:
                    rows.append({
                        "name": "ble", "label": "ble", "kind": "ble",
                        "state": "connected", "connected": True,
                        "rtt_ms": None, "errors": 0, "last_error": "", "last_error_type": "",
                        "devices": ble_devs, "push": True, "host": "", "channel": "passive",
                        "enabled": True, "source": "auto", "reason": "passive BLE / ESPHome proxy", "built": True,
                    })
        if any(r.get("kind") == "central_mips" and r.get("connected") for r in rows):
            for r in rows:
                if (
                    r.get("kind") == "central_mips"
                    and r.get("built")
                    and not r.get("connected")
                    and not r.get("devices")
                    and r.get("state") in ("idle", "connecting", "no_hub")
                ):
                    r["state"] = "standby"
                    r["errors"] = 0
                    r["last_error"] = ""
                    r["last_error_type"] = ""
        gw_root_connected = [r for r in rows if r.get("kind") == "gateway_root" and r.get("connected")]
        if gw_root_connected:
            connected_local_trs = [
                tr
                for _, tr in router_trs
                if bool(getattr(getattr(tr, "health", None), "connected", False))
                and sa.kind_str(tr.kind) not in ("cloud", "cloud_push", "ha_cloud")
            ]
            for r in rows:
                if r.get("kind") != "gateway_root" or not r.get("built"):
                    continue
                t = tr_by_row_name.get(r["name"])
                bridge = getattr(t, "bridge", None) if t is not None else None
                gw_did_fn = getattr(bridge, "_gateway_did", None) if bridge is not None else None
                gw_did = gw_did_fn() if callable(gw_did_fn) else ""
                if r.get("connected"):
                    if not any(o is not r for o in gw_root_connected):
                        continue
                    can_reach = getattr(t, "can_reach", None)
                    standby_fn = getattr(t, "is_standby_for", None)
                    if callable(can_reach):
                        active_subs = sum(
                            1
                            for did in dids
                            if did != gw_did and can_reach(did) and not (callable(standby_fn) and standby_fn(did))
                        )
                        standby_subs = sum(
                            1
                            for did in dids
                            if did != gw_did and can_reach(did) and callable(standby_fn) and standby_fn(did)
                        )
                        if active_subs == 0 and (
                            standby_subs > 0
                            or any(o is not r and int(o.get("devices") or 0) > 1 for o in gw_root_connected)
                        ):
                            r["state"] = "standby"
                            r["devices"] = 0
                    continue
                if not r.get("devices"):
                    br_devs = (getattr(bridge, "devices", None) or {}).values() if bridge is not None else ()
                    has_stranded = bool(
                        gw_did
                        and any(
                            d_info.did != gw_did
                            and d_info.did not in excluded
                            and getattr(d_info, "parent_did", None) == gw_did
                            and not any(tr.can_reach(d_info.did) for tr in connected_local_trs)
                            for d_info in br_devs
                        )
                    )
                    if not has_stranded:
                        r["state"] = "standby"
                        r["errors"] = 0
                        r["last_error"] = ""
                        r["last_error_type"] = ""
        entries_fn = getattr(getattr(getattr(self, "hass", None), "config_entries", None), "async_entries", None)
        if callable(entries_fn) and not any(r.get("name") == "home_connect" for r in rows):
            with contextlib.suppress(Exception):
                hc_ents = [
                    e for e in (entries_fn("home_connect") or ())
                    if getattr(e, "disabled_by", None) is None and getattr(e, "source", None) != "ignore"
                ]
                if hc_ents:
                    hc_n = sum(1 for d in dids if str(d).startswith("homeconnect:"))
                    is_zh = str(self.language or "").lower().startswith("zh")
                    rows.append({
                        "name": "home_connect",
                        "label": "Home Connect 云端" if is_zh else "Home Connect Cloud",
                        "kind": "ha_cloud",
                        "state": "connected",
                        "connected": True,
                        "rtt_ms": None,
                        "errors": 0,
                        "last_error": "",
                        "last_error_type": "",
                        "devices": hc_n,
                        "push": True,
                        "host": "",
                        "channel": "cloud",
                        "enabled": True,
                        "source": "ha_integration",
                        "reason": "Home Connect HA fallback",
                        "built": True,
                    })
        return rows

    def cloud_payload(self) -> dict[str, Any]:
        acc = self.account
        summ = acc.summary() if acc is not None else {}
        cfg_region = self.option("cloud_region", "cn")
        region = summ.get("region") or cfg_region
        methods = acc.methods(cfg_region) if acc is not None and hasattr(acc, "methods") else []
        return {"logged_in": bool(summ.get("logged_in")), "user": summ.get("user") or "",
                "region": region, "devices": summ.get("devices", 0),
                "last_sync": int(summ["fetched_at"]) if summ.get("fetched_at") else None,
                "methods": methods if acc is not None else []}

    def central_ssh_payload(self, opts: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Secret-free view of the hardware central hub SSH fast-link configuration."""
        src = opts if opts is not None else self.option("central_ssh", {})
        cssh = src.get("central_ssh") if isinstance(src, Mapping) and "central_ssh" in src else src
        if not isinstance(cssh, Mapping):
            cssh = {}
        return {
            "enabled": bool(cssh.get("enabled")),
            "host": str(cssh.get("host") or ""),
            "port": int(cssh.get("port") or 22),
            "user": str(cssh.get("user") or "root"),
            "key_path": str(cssh.get("key_path") or ""),
            "has_password": bool(cssh.get("password")),
            "mode": str(cssh.get("mode") or "ssh_tunnel"),
            "remote_port": int(cssh.get("remote_port") or 0),
            "lan_port": int(cssh.get("lan_port") or 18889),
            "plaintext": bool(cssh.get("plaintext", True)),
        }

    def hubs_payload(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        opts = self.options
        built: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            if r.get("built"):
                built.setdefault(r["kind"], []).append(r)
        xr = (built.get("xiaomihub") or [None])[0]
        xh_disabled = ((opts.get("transports") or {}).get("xiaomihub") or {}).get("enabled") is False
        xh = {"found": xr is not None, "name": "xiaomihub", "host": opts["xiaomihub"].get("host") or "",
              "state": xr["state"] if xr else ("disabled" if xh_disabled else "idle"),
              "rtt_ms": xr["rtt_ms"] if xr else None, "devices": xr["devices"] if xr else None,
              "channel": xr.get("channel") if xr else None}
        hosts = [str(h.get("host") or "") for h in opts.get("central_hosts") or []]
        exp_fn = getattr(self.account, "central_cert_expires", None)
        cert_exp = exp_fn() if callable(exp_fn) else None
        central = [{"name": r["name"], "host": r.get("host") or (hosts[i] if i < len(hosts) else ""),
                    "state": r["state"],
                    "channel": r.get("channel") or "mtls",
                    "rtt_ms": r["rtt_ms"], "devices": r["devices"],
                    "cert_expires": int(cert_exp) if cert_exp else None}
                   for i, r in enumerate(built.get("central_mips") or [])]
        if not central:
            pending_central: dict[str, dict[str, Any]] = {}
            snap_fn = getattr(getattr(self, "stack", None), "snapshot", None)
            snap = snap_fn() if callable(snap_fn) else None
            extra_hubs = snap.get("extra_hubs") if isinstance(snap, Mapping) else None
            for item in (*(extra_hubs or ()), *(opts.get("central_hosts") or ())):
                if isinstance(item, Mapping):
                    h_host = str(item.get("host") or "").strip()
                    h_name = str(item.get("name") or "").strip()
                else:
                    h_host = str(getattr(item, "host", "") or "").strip()
                    h_name = str(getattr(item, "name", "") or "").strip()
                if not h_host:
                    continue
                cur = pending_central.get(h_host)
                if cur is None:
                    pending_central[h_host] = {
                        "name": h_name or h_host,
                        "host": h_host,
                        "state": "waiting_certs",
                        "channel": "mtls",
                        "rtt_ms": None,
                        "devices": None,
                        "cert_expires": int(cert_exp) if cert_exp else None,
                    }
                elif h_name and cur["name"] == h_host:
                    cur["name"] = h_name
            central = list(pending_central.values())
        gw_rows = built.get("gateway_root") or []
        gw_by_host = {str(r["host"]): r for r in gw_rows if r.get("host")}
        raw_gateways = opts.get("gateways") or ()
        ip_to_model: dict[str, str] = {}
        if raw_gateways:
            for d_info in self.hub.devices.values():
                if d_info.ip and d_info.model and d_info.ip not in ip_to_model:
                    ip_to_model[d_info.ip] = d_info.model
        gateways = []
        for g in raw_gateways:
            if not isinstance(g, Mapping):
                continue
            g_host = g.get("host")
            r = gw_by_host.get(str(g_host), {}) if g_host else {}
            model = ip_to_model.get(g_host, "") if g_host else ""
            gateways.append({"host": g_host, "name": g.get("model_class") or g_host,
                             "model": model, "rooted": True, "state": r.get("state") or "idle",
                             "devices": r.get("devices")})
        from .ecosystems import aqara as aqara_mod

        platforms = list(getattr(self.stack, "platforms", None) or [])
        aqara = aqara_mod.hub_rows(opts, platforms)
        central_hosts = [
            {"host": str(h.get("host") or ""), "port": int(h.get("port") or 18883),
             "name": str(h.get("name") or "")}
            for h in opts.get("central_hosts") or []
            if isinstance(h, Mapping) and h.get("host")
        ]
        out: dict[str, Any] = {
            "xiaomihub": xh,
            "central": central,
            "central_hosts": central_hosts,
            "central_ssh": self.central_ssh_payload(opts),
            "gateways": gateways,
            "aqara": aqara,
        }
        zh_fn = getattr(aqara_mod, "zhonghong_hub_row", None)
        if callable(zh_fn):
            out["zhonghong"] = zh_fn(opts, platforms, getattr(self.stack, "transports", ()))
        return out

    def _migrate_in_advanced(self) -> bool:
        """Fast in-memory check for demoting the migration tab into Advanced."""
        opts = getattr(getattr(self, "entry", None), "options", None)
        if isinstance(opts, Mapping):
            panel = opts.get("panel")
            if isinstance(panel, Mapping) and panel.get("migration_adapted"):
                return True
        hub = getattr(self, "hub", None)
        devices = getattr(hub, "devices", None)
        if not devices:
            return False
        ce = getattr(getattr(self, "hass", None), "config_entries", None)
        async_entries = getattr(ce, "async_entries", None)
        if not callable(async_entries):
            return False
        try:
            entries = async_entries()
        except TypeError:
            entries = []
            for dom in _MIGRATION_SOURCE_DOMAINS:
                try:
                    entries.extend(async_entries(dom) or ())
                except Exception:
                    return False
        except Exception:
            return False
        if entries is None:
            return False
        for ent in entries:
            if (
                getattr(ent, "domain", None) in _MIGRATION_SOURCE_DOMAINS
                and getattr(ent, "disabled_by", None) is None
            ):
                return False
        return True

    def status_payload(self) -> dict[str, Any]:
        """``unihome/status`` (docs/ui.md)."""
        rows = self.transport_rows()
        if not self.latency_history:
            self.sample_latency(rows)
        return {
            "version": integration_version(),
            "counts": self.counts(),
            "transports": rows,
            "latency_history": {k: list(v) for k, v in self.latency_history.items()},
            "cloud": self.cloud_payload(),
            "hubs": self.hubs_payload(rows),
            "mode": self.entry.data.get("mode"),
            "warnings": list(getattr(self.stack, "warnings", None) or []),
            "uptime_s": round(time.time() - self.started),
            "excluded": len(self.excluded),
            "hidden_tabs": hidden_tabs_from_options(dict(self.entry.options)),
            "migrate_in_advanced": self._migrate_in_advanced(),
            "ble_self_heal_history": (
                self._mesh_self_healer.history_list()
                if getattr(self, "_mesh_self_healer", None) is not None
                else []
            ),
            "ble_self_heal_pending": (
                self._mesh_self_healer._pending_manual_rows()
                if getattr(self, "_mesh_self_healer", None) is not None
                else []
            ),
            "router_ble_proxies": (
                self._router_ble.snapshot()
                if getattr(self, "_router_ble", None) is not None
                else []
            ),
        }

    @callback
    def _on_ha_reg_updated(self, ev: Any = None) -> None:
        event_type = getattr(ev, "event_type", None)
        data = getattr(ev, "data", None)
        sig_cache = getattr(self, "_dev_reg_sig", None)
        if event_type == "device_registry_updated" and isinstance(data, Mapping):
            dev_id = data.get("device_id")
            if dev_id:
                dev_reg, _ = self._reg_lookups()
                dev_entry = (
                    dev_reg.async_get(dev_id)
                    if dev_reg is not None and callable(getattr(dev_reg, "async_get", None))
                    else None
                )
                idents = getattr(dev_entry, "identifiers", ()) or ()
                uh_dids = [
                    str(ident[1])
                    for ident in idents
                    if isinstance(ident, (tuple, list)) and len(ident) >= 2 and ident[0] == DOMAIN
                ]
                has_ext = any(
                    isinstance(ident, (tuple, list)) and len(ident) >= 2 and ident[0] != DOMAIN
                    for ident in idents
                )
                if uh_dids and not has_ext:
                    idx = getattr(self, "_did_to_dev_id", None)
                    for d in uh_dids:
                        if isinstance(sig_cache, dict):
                            sig_cache.pop(d, None)
                        if isinstance(idx, dict):
                            idx.pop(d, None)
                    return
                self._ext_reg_gen = int(getattr(self, "_ext_reg_gen", 0)) + 1
                self._ext_reg_idx = None
                self._ext_reg_idx_fp = None
                idx = getattr(self, "_did_to_dev_id", None)
                if isinstance(idx, dict):
                    gone = [d for d, did_ref in idx.items() if did_ref == dev_id]
                    for d in gone:
                        idx.pop(d, None)
                        if isinstance(sig_cache, dict):
                            sig_cache.pop(d, None)
                elif isinstance(sig_cache, dict):
                    sig_cache.clear()
                return
        self._did_to_dev_id = None
        if sig_cache is not None:
            sig_cache.clear()
        self._ext_reg_gen = int(getattr(self, "_ext_reg_gen", 0)) + 1
        self._ext_reg_idx = None
        self._ext_reg_idx_fp = None

    def _resolve_did_for_reg_entry(self, reg_entry: Any) -> str | None:
        uid = str(getattr(reg_entry, "unique_id", "") or "")
        mgr = getattr(self, "manager", None)
        if uid and mgr is not None:
            ent = (getattr(mgr, "objects", None) or {}).get(uid)
            ent_did = getattr(ent, "did", None)
            if isinstance(ent_did, str) and ent_did:
                return ent_did
            descs = getattr(mgr, "descs", None) or {}
            best_did: str | None = None
            for cand in descs:
                if uid.startswith(f"{cand}_") and (best_did is None or len(cand) > len(best_did)):
                    best_did = cand
            if best_did is not None:
                return best_did
        dev_id = getattr(reg_entry, "device_id", None)
        if dev_id:
            dev_reg, _ = self._reg_lookups()
            if dev_reg is not None and callable(getattr(dev_reg, "async_get", None)):
                ha_dev = dev_reg.async_get(dev_id)
                for ident in getattr(ha_dev, "identifiers", ()) or ():
                    if isinstance(ident, tuple) and len(ident) == 2 and ident[0] == DOMAIN:
                        return str(ident[1])
        return None

    async def _async_refresh_enabled_device(self, did: str) -> None:
        if getattr(self, "_stopped", False) or did in self.excluded:
            return
        try:
            await self.hub.refresh(did)
        except Exception as err:
            _LOG.debug("post-enable refresh of %s failed: %s", did, type(err).__name__)
        else:
            self._notify(did, "prop", None)

    @callback
    def _on_entity_reg_updated(self, ev: Any = None) -> None:
        if getattr(self, "_stopped", False):
            return
        data = getattr(ev, "data", None)
        if not isinstance(data, Mapping) or data.get("action") != "update":
            return
        changes = data.get("changes")
        if not isinstance(changes, Mapping) or "disabled_by" not in changes:
            return
        entity_id = data.get("entity_id")
        if not entity_id:
            return
        reg = self._ent_reg_lookup()
        reg_entry = reg.async_get(entity_id) if reg is not None else None
        if reg_entry is None or getattr(reg_entry, "platform", None) != DOMAIN:
            return
        did = self._resolve_did_for_reg_entry(reg_entry)
        if not did or did in self.excluded:
            return
        loop = getattr(getattr(self, "hass", None), "loop", None)
        if getattr(self, "_panel_subs", None) and loop is not None:
            state_only = getattr(self, "_dirty_state_only", None)
            if state_only is not None:
                state_only.discard(did)
            self._dirty.add(did)
            if self._flush_handle is None:
                self._flush_handle = loop.call_later(PUSH_COALESCE_S, self._flush_panel)
        if getattr(reg_entry, "disabled_by", None) is None:
            handles = getattr(self, "_enable_refresh_handles", None)
            if handles is None:
                handles = self._enable_refresh_handles = {}
            prev = handles.pop(did, None)
            if prev is not None:
                prev.cancel()
            if loop is not None and callable(getattr(loop, "call_later", None)):
                def _fire() -> None:
                    handles.pop(did, None)
                    self._spawn(self._async_refresh_enabled_device(did))
                handles[did] = loop.call_later(0.5, _fire)
            else:
                self._spawn(self._async_refresh_enabled_device(did))

    def _invalidate_reg_cache(self) -> None:
        self._did_to_dev_id = None
        self._ext_reg_gen = int(getattr(self, "_ext_reg_gen", 0)) + 1
        self._ext_reg_idx = None
        self._ext_reg_idx_fp = None

    def _reg_lookups(self) -> tuple[Any, Any]:
        try:
            from homeassistant.helpers import area_registry as ar
            from homeassistant.helpers import device_registry as dr

            return dr.async_get(self.hass), ar.async_get(self.hass)
        except Exception:
            return None, None

    def _ent_reg_lookup(self) -> Any:
        try:
            from homeassistant.helpers import entity_registry as er

            return er.async_get(self.hass)
        except Exception:
            return None

    def _rebuild_dev_index(self, dev_reg: Any, devices_map: Any = None) -> dict[str, str]:
        idx: dict[str, str] = {}
        entry_id = getattr(self.entry, "entry_id", None)
        for d in _util.iter_device_entries(dev_reg):
            dev_id = getattr(d, "id", None)
            if not dev_id:
                continue
            own_entry = bool(entry_id and entry_id in _util.device_config_entry_ids(d))
            for ident in getattr(d, "identifiers", ()) or ():
                if isinstance(ident, tuple) and len(ident) == 2 and ident[0] == DOMAIN:
                    if own_entry:
                        idx[ident[1]] = dev_id
                    else:
                        idx.setdefault(ident[1], dev_id)
        self._did_to_dev_id = idx
        self._reg_idx_src = dev_reg
        dm = devices_map if devices_map is not None else getattr(dev_reg, "devices", None)
        self._reg_idx_fp = (len(dm), next(reversed(dm), None) if dm else None) if isinstance(dm, Mapping) else None
        return idx

    def _lookup_ha_device(self, dev_reg: Any, did: str) -> Any:
        if dev_reg is None:
            return None
        if callable(getattr(dev_reg, "async_get_device_by_identifier", None)) or callable(
            getattr(dev_reg, "async_get_devices", None)
        ):
            return get_device_by_did(dev_reg, did, getattr(self.entry, "entry_id", None))
        devices_map = getattr(dev_reg, "devices", None)
        if (
            not isinstance(devices_map, Mapping)
            or "async_get_device" in getattr(dev_reg, "__dict__", {})
        ):
            return get_device_by_did(dev_reg, did, getattr(self.entry, "entry_id", None))
        fp = (len(devices_map), next(reversed(devices_map), None) if devices_map else None)
        idx = self._did_to_dev_id
        if idx is None or self._reg_idx_src is not dev_reg or self._reg_idx_fp != fp:
            idx = self._rebuild_dev_index(dev_reg, devices_map)
        dev_id = idx.get(did)
        if dev_id is None:
            return None
        get_dev = getattr(dev_reg, "async_get", None)
        ha_dev = get_dev(dev_id) if callable(get_dev) else devices_map.get(dev_id)
        if ha_dev is None:
            idx = self._rebuild_dev_index(dev_reg, devices_map)
            dev_id = idx.get(did)
            if dev_id is None:
                return None
            return get_dev(dev_id) if callable(get_dev) else devices_map.get(dev_id)
        return ha_dev

    def _reg_name_and_room(
        self,
        did: str,
        info: Any,
        *,
        _dev_reg: Any = None,
        _area_reg: Any = None,
    ) -> tuple[str, str | None]:
        """Resolve user-customized HA device name and area name without exposing registry IDs."""
        name = (getattr(info, "name", None) or getattr(info, "model", None) or did)
        room = room_of(info)
        dev_reg = _dev_reg
        area_reg = _area_reg
        if dev_reg is None:
            dev_reg, area_reg = self._reg_lookups()
        if dev_reg is not None:
            try:
                ha_dev = self._lookup_ha_device(dev_reg, did)
                if ha_dev is not None:
                    custom = (getattr(ha_dev, "name_by_user", None) or "").strip()
                    if custom:
                        name = custom
                    area_id = getattr(ha_dev, "area_id", None)
                    if area_id and area_reg is not None:
                        get_area = getattr(area_reg, "async_get_area", None)
                        area = get_area(area_id) if callable(get_area) else None
                        if area is None:
                            areas = getattr(area_reg, "areas", None)
                            area = areas.get(area_id) if isinstance(areas, Mapping) else None
                        aname = getattr(area, "name", None) if area is not None else None
                        if aname:
                            room = str(aname)
            except Exception:
                pass
        return str(name), room

    def rooms(self) -> list[str]:
        active = [d for d in self.hub.devices.values() if d.did not in self.excluded]
        dev_reg, area_reg = self._reg_lookups()
        rooms = {
            r
            for r in (
                self._reg_name_and_room(d.did, d, _dev_reg=dev_reg, _area_reg=area_reg)[1]
                for d in active
            )
            if r
        }
        for row in self._bridged_ha_cache.values():
            if not row.get("excluded") and row.get("room"):
                rooms.add(str(row["room"]))
        if not self.hub.devices and self.account is not None:
            rooms |= set(self.account.summary().get("rooms") or ())
        return sorted(rooms)

    def _home_overrides(self) -> dict[str, str]:
        if getattr(self, "entry", None) is None:
            return {}
        raw = self.option("device_homes")
        if not isinstance(raw, Mapping):
            return {}
        return {
            str(k).strip(): str(v).strip()
            for k, v in raw.items()
            if str(k).strip() and str(v or "").strip()
        }

    def _home_lookup_maps(
        self,
        rows: Iterable[Mapping[str, Any]] = (),
        *,
        overrides: Mapping[str, str] | None = None,
    ) -> tuple[dict[str, set[str]], dict[str, set[str]], set[str]]:
        """Build ``(exact_room_to_homes, folded_room_to_homes, known_homes)``."""
        exact: dict[str, set[str]] = {}
        folded: dict[str, set[str]] = {}
        known_homes: set[str] = set()

        def _add(room: str, home: str) -> None:
            r_s = str(room or "").strip()
            h_s = str(home or "").strip()
            if not h_s:
                return
            known_homes.add(h_s)
            if r_s:
                exact.setdefault(r_s, set()).add(h_s)
                folded.setdefault(r_s.casefold(), set()).add(h_s)

        acct = getattr(self, "account", None)
        if acct is not None:
            kr_fn = getattr(acct, "known_rooms", None)
            if callable(kr_fn):
                for rname, hname in kr_fn() or ():
                    _add(str(rname or ""), str(hname or ""))
            data = getattr(acct, "data", None)
            if isinstance(data, Mapping):
                for h_row in data.get("homes") or ():
                    if isinstance(h_row, Mapping):
                        hname = str(h_row.get("name") or "").strip()
                        if hname:
                            known_homes.add(hname)

        has_rows = False
        for row in rows:
            has_rows = True
            if not isinstance(row, Mapping):
                continue
            _add(str(row.get("room") or ""), str(row.get("home") or ""))

        if not has_rows:
            hub = getattr(self, "hub", None)
            devs = getattr(hub, "devices", None)
            if isinstance(devs, Mapping):
                for dev in devs.values():
                    extra = getattr(dev, "extra", None)
                    hname = (
                        str(extra.get("home") or extra.get("home_name") or "").strip()
                        if isinstance(extra, Mapping)
                        else ""
                    )
                    _add(str(room_of(dev) or ""), hname)

        ovr = overrides if overrides is not None else self._home_overrides()
        for h_val in ovr.values():
            h_s = str(h_val or "").strip()
            if h_s:
                known_homes.add(h_s)

        return exact, folded, known_homes

    def _resolve_device_home(
        self,
        did: str,
        room: str | None,
        base_home: str = "",
        *,
        overrides: Mapping[str, str] | None = None,
        room_homes: tuple[dict[str, set[str]], dict[str, set[str]], set[str]] | None = None,
    ) -> str:
        """Resolve effective home: explicit override -> device home -> unambiguous room/single-home inference."""
        ovr = overrides if overrides is not None else self._home_overrides()
        ov = str(ovr.get(did) or "").strip()
        if ov:
            return ov
        bh = str(base_home or "").strip()
        if bh:
            return bh
        r_s = str(room or "").strip()
        if not r_s:
            return ""
        exact, folded, known_homes = room_homes if room_homes is not None else self._home_lookup_maps(overrides=ovr)
        hits = exact.get(r_s)
        if hits:
            return next(iter(hits)) if len(hits) == 1 else ""
        fhits = folded.get(r_s.casefold())
        if fhits:
            return next(iter(fhits)) if len(fhits) == 1 else ""
        if len(known_homes) == 1:
            return next(iter(known_homes))
        return ""

    def resolve_device_home_for_did(
        self,
        did: str,
        room: str | None = None,
        *,
        _home_overrides: Mapping[str, str] | None = None,
        _room_homes: tuple[dict[str, set[str]], dict[str, set[str]], set[str]] | None = None,
        _dev_reg: Any = None,
        _area_reg: Any = None,
    ) -> str:
        """Resolve effective home for ``did`` using current options, registry area, and account rooms."""
        hub = getattr(self, "hub", None)
        info = hub.device(did) if did and hub is not None and callable(getattr(hub, "device", None)) else None
        extra = getattr(info, "extra", None) if info is not None else None
        base_home = str(extra.get("home") or extra.get("home_name") or "").strip() if isinstance(extra, Mapping) else ""
        eff_room = str(room).strip() if room is not None else ""
        if room is None:
            if info is not None:
                eff_room = str(
                    self._reg_name_and_room(did, info, _dev_reg=_dev_reg, _area_reg=_area_reg)[1] or ""
                ).strip()
            else:
                cached = getattr(self, "_bridged_ha_cache", None)
                crow = cached.get(did) if isinstance(cached, Mapping) else None
                if isinstance(crow, Mapping):
                    ha_dev_id = str(crow.get("ha_device_id") or "").strip()
                    if ha_dev_id:
                        dev_reg, area_reg = (
                            (_dev_reg, _area_reg)
                            if (_dev_reg is not None or _area_reg is not None)
                            else self._reg_lookups()
                        )
                        ha_dev = (
                            dev_reg.async_get(ha_dev_id)
                            if dev_reg is not None and callable(getattr(dev_reg, "async_get", None))
                            else None
                        )
                        area_id = getattr(ha_dev, "area_id", None) if ha_dev is not None else None
                        if area_id and area_reg is not None:
                            get_area = getattr(area_reg, "async_get_area", None)
                            area = get_area(area_id) if callable(get_area) else None
                            if area is None and isinstance(getattr(area_reg, "areas", None), Mapping):
                                area = area_reg.areas.get(area_id)
                            eff_room = str(getattr(area, "name", None) or "").strip()
                    if not eff_room:
                        eff_room = str(crow.get("room") or "").strip()
        resolved = self._resolve_device_home(
            did,
            eff_room,
            base_home,
            overrides=_home_overrides,
            room_homes=_room_homes,
        )
        cached = getattr(self, "_bridged_ha_cache", None)
        if did and isinstance(cached, Mapping) and did in cached and isinstance(cached[did], dict):
            if resolved:
                cached[did]["home"] = resolved
            else:
                cached[did].pop("home", None)
        return resolved

    def resolve_devices_home_batch(self, items: Sequence[tuple[str, str | None]]) -> list[str]:
        """Resolve effective homes for selected ``(did, room)`` pairs building room/home maps at most once."""
        if not items:
            return []
        ovr = self._home_overrides()
        dev_reg, area_reg = self._reg_lookups()
        room_homes: tuple[dict[str, set[str]], dict[str, set[str]], set[str]] | None = None
        out: list[str] = []
        hub = getattr(self, "hub", None)
        dev_fn = getattr(hub, "device", None) if hub is not None else None
        cached = getattr(self, "_bridged_ha_cache", None)

        def _ensure_room_homes() -> tuple[dict[str, set[str]], dict[str, set[str]], set[str]]:
            nonlocal room_homes
            if room_homes is None:
                room_homes = self._home_lookup_maps(overrides=ovr)
            return room_homes

        for raw_did, raw_room in items:
            did = str(raw_did or "").strip()
            if did and did in ovr:
                resolved = str(ovr[did] or "").strip()
                if resolved and isinstance(cached, Mapping) and did in cached and isinstance(cached[did], dict):
                    cached[did]["home"] = resolved
                out.append(resolved)
                continue
            info = dev_fn(did) if (did and callable(dev_fn)) else None
            extra = getattr(info, "extra", None) if info is not None else None
            base_home = (
                str(extra.get("home") or extra.get("home_name") or "").strip()
                if isinstance(extra, Mapping)
                else ""
            )
            if base_home:
                if did and isinstance(cached, Mapping) and did in cached and isinstance(cached[did], dict):
                    cached[did]["home"] = base_home
                out.append(base_home)
                continue
            eff_room = str(raw_room).strip() if raw_room is not None else ""
            if raw_room is None and info is not None:
                eff_room = str(
                    self._reg_name_and_room(did, info, _dev_reg=dev_reg, _area_reg=area_reg)[1] or ""
                ).strip()
            elif raw_room is None and did and isinstance(cached, Mapping):
                crow = cached.get(did)
                if isinstance(crow, Mapping):
                    eff_room = str(crow.get("room") or "").strip()
            if not eff_room:
                if did and isinstance(cached, Mapping) and did in cached and isinstance(cached[did], dict):
                    cached[did].pop("home", None)
                out.append("")
                continue
            rh = _ensure_room_homes()
            out.append(
                self.resolve_device_home_for_did(
                    did,
                    room=eff_room,
                    _home_overrides=ovr,
                    _room_homes=rh,
                    _dev_reg=dev_reg,
                    _area_reg=area_reg,
                )
            )
        return out

    def devices_payload(self) -> dict[str, Any]:
        from .core.ha_entity_cards import collect_panel_device_rows as collect_ha_entity_card_rows
        from .ecosystems.appliances import collect_bridged_ha_devices

        dids = list(self.hub.devices)
        home_overrides = self._home_overrides()
        if dids:
            routes = self._routes_batch(dids)
            transports = self._router_transports()
            manual_keys = {k.upper() for k in (self.option("ble_bindkeys") or {})}
            dev_reg, area_reg = self._reg_lookups()
            ent_reg = self._ent_reg_lookup()
            dev_rows = [
                self.device_payload(
                    d,
                    _route=routes.get(d),
                    _transports=transports,
                    _manual_keys=manual_keys,
                    _dev_reg=dev_reg,
                    _area_reg=area_reg,
                    _ent_reg=ent_reg,
                    _home_overrides=home_overrides,
                    _from_batch=True,
                )
                for d in dids
            ]
        else:
            dev_rows = []
        bridged = collect_bridged_ha_devices(self.hass, dev_rows, excluded=self.excluded, lang=self.language)
        video = getattr(self, "video", None)
        if video is not None:
            bridged.extend(video.collect_panel_device_rows())
        lg_mgr = getattr(self, "light_groups", None)
        if lg_mgr is not None:
            bridged.extend(lg_mgr.collect_panel_device_rows())
        if self.is_esphome_enabled() and self.esphome_bridge is not None:
            existing_esp = dev_rows if not bridged else (bridged if not dev_rows else dev_rows + bridged)
            bridged.extend(
                self.esphome_bridge.collect_panel_device_rows(
                    existing_esp, excluded=self.excluded, lang=self.language
                )
            )
        raw_cards = self.option("ha_entity_cards")
        if raw_cards:
            existing_eids = {
                str(e.get("entity_id") or "").strip().lower()
                for row in (dev_rows + bridged)
                for e in (row.get("entities") or ())
                if isinstance(e, Mapping) and e.get("entity_id")
            }
            bridged.extend(
                collect_ha_entity_card_rows(
                    self.hass,
                    raw_cards,
                    existing_entity_ids=existing_eids,
                    lang=self.language,
                )
            )
        if home_overrides:
            for r in bridged:
                did_s = str(r.get("did") or "")
                ov = home_overrides.get(did_s)
                if ov:
                    r["home"] = ov
        self._bridged_ha_cache = {str(r["did"]): r for r in bridged if r.get("did")}
        if bridged:
            dev_rows.extend(bridged)
        room_homes = self._home_lookup_maps(dev_rows, overrides=home_overrides)
        for r in dev_rows:
            if not r.get("home") and r.get("room"):
                inferred_home = self._resolve_device_home(
                    str(r.get("did") or ""),
                    str(r.get("room") or ""),
                    "",
                    overrides=home_overrides,
                    room_homes=room_homes,
                )
                if inferred_home:
                    r["home"] = inferred_home
        rooms_set = {
            str(r["room"])
            for r in dev_rows
            if not r.get("removed") and not r.get("excluded") and r.get("room")
        }
        if not dids and self.account is not None:
            rooms_set |= {str(r) for r in (self.account.summary().get("rooms") or []) if r}
        return {
            "devices": dev_rows,
            "rooms": sorted(rooms_set),
            "rev": int(getattr(self, "_devices_rev", 1) or 1),
        }

    def _routes_batch(self, dids: list[str]) -> dict[str, dict[str, Any]]:
        fn = getattr(self.stack.router, "snapshot", None)
        if not callable(fn) or not dids:
            return {}
        try:
            snap = fn(dids) or {}
            return {d: dict(v) for d, v in snap.items() if isinstance(v, Mapping)}
        except Exception:
            return {}

    def _bindkey(self, info: Any, _manual_keys: set[str] | None = None) -> tuple[str, str | None] | None:
        if info.protocol not in ("ble", "mesh", "ble_mesh") and not info.mac:
            return None
        manual = (
            _manual_keys
            if _manual_keys is not None
            else {k.upper() for k in (self.option("ble_bindkeys") or {})}
        )
        if info.mac and info.mac.upper() in manual:
            return "set", "manual"
        src = self.account.bindkey_source(info.did) if self.account is not None and hasattr(
            self.account, "bindkey_source") else None
        if src:
            return "set", src
        if info.protocol in ("ble", "mesh", "ble_mesh"):
            return "missing", None
        return None

    def _badge_explain(self, did: str, route: Mapping[str, Any]) -> Any:
        if "reason" in route:
            router = getattr(self.stack, "router", None)
            cls, orig_ex = _transport_router_explain()
            if (
                cls is not None
                and type(router) is cls
                and "explain" not in getattr(router, "__dict__", {})
                and type(router).explain is orig_ex
            ):
                p0 = route.get("path")
                order = [p0, *(route.get("fallbacks") or ())] if p0 else []
                return {"order": order, "reason": route.get("reason")}
        return self.explain(did)

    def _device_route_state(
        self,
        did: str,
        info: Any,
        *,
        _route: Mapping[str, Any] | None = None,
        _transports: list[tuple[str, Any]] | None = None,
        _skip_ha_merge: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Compute live route telemetry, path list, and route badge for *did*."""
        route = dict(_route) if _route is not None else self.route(did)
        router = getattr(self.stack, "router", None)
        tr_cls, _ = _transport_router_explain()
        fast_summary = (
            getattr(router, "path_summary", None)
            if tr_cls is not None
            and type(router) is tr_cls
            and "metrics" not in getattr(router, "__dict__", {})
            and "path_metrics" not in self.__dict__
            else None
        )
        metrics = None if callable(fast_summary) else self.path_metrics(did)
        paths = []
        for name, t in (_transports if _transports is not None else self._router_transports()):
            try:
                if not t.can_reach(did):
                    continue
            except Exception:
                continue
            h = getattr(t, "health", None)
            if fast_summary is not None:
                p50, is_open = fast_summary(t, did, name)
            else:
                m = (metrics or {}).get(name) or {}
                p50 = m.get("p50_ms")
                is_open = m.get("circuit") == "open"
            if p50 is None:
                p50 = getattr(h, "rtt_ms_ewma", None)
            paths.append({
                "name": name,
                "kind": sa.kind_str(t.kind),
                "p50_ms": p50,
                "available": bool(getattr(h, "connected", False)) and not is_open,
            })
        pinned = route.get("pinned", self.pins.get(did))
        sources = sorted(sa.kind_str(s) for s in self.hub.sources(did))
        chosen_path = route.get("path") or (paths[0]["name"] if paths else None)
        chosen_kind = route.get("kind") or (paths[0]["kind"] if paths else None)
        chosen_p50 = route.get("p50_ms")
        if chosen_p50 is None and chosen_path:
            for p_row in paths:
                if p_row.get("name") == chosen_path and p_row.get("p50_ms") is not None:
                    chosen_p50 = p_row["p50_ms"]
                    break
        fallbacks = list(route.get("fallbacks") or [p["name"] for p in paths[1:]])
        ble = getattr(getattr(self, "stack", None), "ble", None)
        can_reach_ble = getattr(ble, "can_reach", None) if ble is not None else None
        router_push = getattr(router, "push_sources", None)
        ble_seen = bool(
            "ble" in sources
            or (callable(can_reach_ble) and can_reach_ble(did))
            or (callable(router_push) and any(sa.kind_str(k) == "ble" for k in (router_push(did) or ())))
        )
        promoted_ble = False
        if ble_seen:
            if not any(p.get("kind") == "ble" for p in paths):
                ble_entry = {"name": "ble", "kind": "ble", "p50_ms": None, "available": True}
                if not chosen_kind or chosen_kind in bdg.CLOUD_KINDS:
                    paths.insert(0, ble_entry)
                else:
                    paths.append(ble_entry)
            if not pinned and (not chosen_kind or chosen_kind in bdg.CLOUD_KINDS):
                if chosen_path and chosen_path != "ble" and chosen_path not in fallbacks:
                    fallbacks.insert(0, chosen_path)
                chosen_path = "ble"
                chosen_kind = "ble"
                chosen_p50 = None
                promoted_ble = True
        healer = getattr(self, "_mesh_self_healer", None)
        pending_reset = bool(healer is not None and healer.is_pending_reset_did(did))
        state_row: dict[str, Any] = {
            "did": did,
            "online": self.available(did),
            "pending_reset": pending_reset,
            "path": chosen_path,
            "kind": chosen_kind,
            "p50_ms": chosen_p50,
            "p95_ms": route.get("p95_ms"),
            "circuit": route.get("circuit"),
            "fallbacks": fallbacks,
            "pinned": pinned or None,
            "paths": paths,
            "sources": sources,
        }
        explain = (
            {"order": [chosen_path, *fallbacks], "reason": "ble_push"}
            if promoted_ble
            else self._badge_explain(did, route)
        )
        state_row["badge"] = bdg.route_badge(state_row, explain, lang=self.language)
        if (
            not _skip_ha_merge
            and getattr(getattr(self, "hass", None), "config_entries", None) is not None
            and (
                did.startswith(_APPLIANCE_PREFIXES)
                or getattr(info, "protocol", "") in _BRIDGED_PROTOCOLS
            )
        ):
            from .ecosystems.appliances import _active_bridged_entries, merge_matched_ha_into_row

            if _active_bridged_entries(self.hass):
                tmp_keys: list[str] = []
                for k, v in (
                    ("mac", getattr(info, "mac", None)),
                    ("model", getattr(info, "model", None)),
                    ("name", getattr(info, "name", None)),
                ):
                    if v and k not in state_row:
                        state_row[k] = v
                        tmp_keys.append(k)
                info_extra = getattr(info, "extra", None)
                if isinstance(info_extra, Mapping):
                    for k in ("ha_id", "vib"):
                        v = info_extra.get(k)
                        if v and k not in state_row:
                            state_row[k] = v
                            tmp_keys.append(k)
                try:
                    merge_matched_ha_into_row(
                        self.hass, state_row, include_entities=False, lang=self.language
                    )
                finally:
                    for k in tmp_keys:
                        state_row.pop(k, None)
        return state_row, route

    def _missing_device_payload(self, did: str) -> dict[str, Any]:
        cached = self._bridged_ha_cache.get(did)
        if cached is not None:
            return dict(cached)
        if did.startswith("ha_"):
            from .ecosystems.appliances import collect_bridged_ha_devices

            for row in collect_bridged_ha_devices(self.hass, (), excluded=self.excluded):
                self._bridged_ha_cache[str(row["did"])] = row
            if did in self._bridged_ha_cache:
                return dict(self._bridged_ha_cache[did])
        if did.startswith("video_") and getattr(self, "video", None) is not None:
            for row in self.video.collect_panel_device_rows():
                self._bridged_ha_cache[str(row["did"])] = row
            if did in self._bridged_ha_cache:
                return dict(self._bridged_ha_cache[did])
        if did.startswith("group.uh_") and getattr(self, "light_groups", None) is not None:
            for row in self.light_groups.collect_panel_device_rows():
                self._bridged_ha_cache[str(row["did"])] = row
            if did in self._bridged_ha_cache:
                return dict(self._bridged_ha_cache[did])
        if did.startswith("ha_ent:"):
            from .core.ha_entity_cards import collect_panel_device_rows as collect_ha_entity_card_rows

            for row in collect_ha_entity_card_rows(self.hass, self.option("ha_entity_cards"), lang=self.language):
                self._bridged_ha_cache[str(row["did"])] = row
            if did in self._bridged_ha_cache:
                return dict(self._bridged_ha_cache[did])
        return {"did": did, "removed": True}

    def device_state_payload(
        self,
        did: str,
        *,
        _route: Mapping[str, Any] | None = None,
        _transports: list[tuple[str, Any]] | None = None,
        _ent_reg: Any = None,
    ) -> dict[str, Any]:
        """Lightweight incremental push payload for prop/availability/route updates."""
        info = self.hub.device(did)
        if info is None:
            return self._missing_device_payload(did)
        row, _ = self._device_route_state(did, info, _route=_route, _transports=_transports)
        cur_vals_fn = getattr(self.manager, "entity_cur_vals", None)
        if callable(cur_vals_fn):
            evals = cur_vals_fn(did, _ent_reg=_ent_reg)
            if evals:
                row["entity_vals"] = evals
        return row

    def device_payload(
        self,
        did: str,
        *,
        _route: Mapping[str, Any] | None = None,
        _transports: list[tuple[str, Any]] | None = None,
        _manual_keys: set[str] | None = None,
        _dev_reg: Any = None,
        _area_reg: Any = None,
        _ent_reg: Any = None,
        _home_overrides: Mapping[str, str] | None = None,
        _room_homes: tuple[dict[str, set[str]], dict[str, set[str]], set[str]] | None = None,
        _from_batch: bool = False,
    ) -> dict[str, Any]:
        """One ``unihome/devices`` row (docs/ui.md). Never carries tokens or keys."""
        info = self.hub.device(did)
        if info is None:
            return self._missing_device_payload(did)
        state_row, _route_dict = self._device_route_state(
            did, info, _route=_route, _transports=_transports, _skip_ha_merge=True
        )
        ent_rows = self.manager.entity_rows(did, _ent_reg=_ent_reg)
        grp_counts = disp.tally_entity_groups(ent_rows)
        dev_cat = _infer_device_category(info.model or "", str(info.urn or ""), ent_rows)
        dev_name, dev_room = self._reg_name_and_room(did, info, _dev_reg=_dev_reg, _area_reg=_area_reg)
        extra = getattr(info, "extra", None) or {}
        base_home = str(extra.get("home") or extra.get("home_name") or "").strip() if isinstance(extra, Mapping) else ""
        if _from_batch:
            ovr_val = str((_home_overrides or {}).get(did) or "").strip()
            dev_home = ovr_val or base_home
        else:
            dev_home = self._resolve_device_home(
                did,
                dev_room,
                base_home,
                overrides=_home_overrides,
                room_homes=_room_homes,
            )
        row: dict[str, Any] = {
            **state_row,
            "name": dev_name,
            "model": info.model,
            **({"model_name": pname} if (pname := self.product_name(info.model)) else {}),
            "room": dev_room,
            **({"home": dev_home} if dev_home else {}),
            "protocol": info.protocol,
            "parent_did": info.parent_did,
            "category": dev_cat,
            "entity_groups": grp_counts,
            "entities": ent_rows,
            "excluded": did in self.excluded,
        }
        if info.ip:
            row["ip"] = info.ip
        if info.mac:
            row["mac"] = info.mac.upper()
        if isinstance(extra, Mapping):
            ha_id_val = str(extra.get("ha_id") or "").strip()
            vib_val = str(extra.get("vib") or "").strip()
            if ha_id_val:
                row["ha_id"] = ha_id_val
            if vib_val:
                row["vib"] = vib_val
            for gkey in ("members", "group_members", "child_dids", "member_dids"):
                raw_m = extra.get(gkey)
                if not raw_m and isinstance(extra.get("extra"), Mapping):
                    raw_m = extra["extra"].get(gkey)
                if isinstance(raw_m, (list, tuple, set)) and raw_m:
                    row["group_members"] = [str(x) for x in raw_m if x]
                    break
        if info.urn:
            row["urn"] = info.urn
        if dev_cat == "lock" or ".lock." in str(info.model or "").lower() or ":lock:" in str(info.urn or "").lower():
            video = getattr(self, "video", None)
            if video is not None:
                lc_eid = video.resolve_lock_camera_entity(did, dev_room)
                if lc_eid:
                    row["lock_camera_eid"] = lc_eid
                if not _from_batch:
                    row["camera_choices"] = video.list_camera_choices()
        sw = sw_version(info)
        if sw:
            row["fw_version"] = sw
        surl = _spec_page_url(info.model, info.urn)
        if surl:
            row["spec_url"] = surl
        bk = self._bindkey(info, _manual_keys=_manual_keys)
        if bk is not None:
            row["bindkey"] = bk[0]
            if bk[1]:
                row["bindkey_source"] = bk[1]
        if (
            not _from_batch
            and getattr(getattr(self, "hass", None), "config_entries", None) is not None
            and (
                did.startswith(_APPLIANCE_PREFIXES)
                or getattr(info, "protocol", "") in _BRIDGED_PROTOCOLS
            )
        ):
            from .ecosystems.appliances import merge_matched_ha_into_row

            merge_matched_ha_into_row(self.hass, row, include_entities=True, lang=self.language)
            if not row.get("home") and row.get("room"):
                inferred = self._resolve_device_home(
                    did,
                    str(row.get("room") or ""),
                    base_home,
                    overrides=_home_overrides,
                    room_homes=_room_homes,
                )
                if inferred:
                    row["home"] = inferred
        return row

    def path_metrics(self, did: str) -> dict[str, Any]:
        fn = getattr(self.stack.router, "metrics", None)
        if not callable(fn):
            return {}
        try:
            return dict(fn(did) or {})
        except Exception:
            return {}

    def explain(self, did: str) -> Any:
        """``router.explain(did)`` when the router offers it (lane route), else None."""
        fn = getattr(self.stack.router, "explain", None)
        if not callable(fn):
            return None
        try:
            return fn(did)
        except Exception:
            return None

    def route(self, did: str) -> dict[str, Any]:
        fn = getattr(self.stack.router, "snapshot", None)
        if not callable(fn):
            return {}
        try:
            return dict((fn([did]) or {}).get(did) or {})
        except Exception:
            return {}

    def status(self) -> dict[str, Any]:
        """Compact status for diagnostics (secret free)."""
        st = self.stack
        metrics = getattr(st.router, "metrics", None)
        snap = getattr(st, "snapshot", None)
        try:
            router = (snap() or {}).get("router") if callable(snap) else None
        except Exception:
            router = None
        return {
            "mode": self.entry.data.get("mode"),
            "cloud_logged_in": self.cloud_payload()["logged_in"],
            "account": self.account.summary() if self.account is not None else None,
            "warnings": list(getattr(st, "warnings", None) or []),
            "router": router,
            "router_metrics": _safe(metrics),
            "ble": getattr(getattr(st, "ble", None), "stats", None),
            "transports": self.transport_rows(),
            "devices": len(self.hub.devices),
            "entities": len(self.manager.known),
            "uptime_s": round(time.time() - self.started),
        }

    # ---------------------------------------------------------------- pins

    def apply_pins(self) -> dict[str, str]:
        """Push the stored path pins (options ``pins``) into the router.

        A pin whose path cannot reach its device yet (cold boot, path still connecting) stays
        pending and is applied when the device shows up or comes online."""
        prev_pins = dict(getattr(self, "pins", {}) or {})
        want = {str(k): str(v) for k, v in (self.option("pins") or {}).items() if v}
        for did in set(self.pins) - set(want):
            self._router_pin(did, None)
        applied = {
            did: name
            for did, name in want.items()
            if self.pins.get(did) == name or self._router_pin(did, name)
        }
        self.pins = applied
        self.pending_pins = {d: n for d, n in want.items() if d not in applied}
        changed_dids = {
            did for did in set(prev_pins) | set(applied) if prev_pins.get(did) != applied.get(did)
        }
        if changed_dids:
            fast_bo = getattr(self, "_fast_occ_backoff", None)
            poll_bo = getattr(self, "_poll_backoff", None)
            for did in changed_dids:
                if isinstance(fast_bo, dict):
                    fast_bo.pop(did, None)
                if isinstance(poll_bo, dict):
                    poll_bo.pop(did, None)
            poll_task = getattr(self, "_poll_task", None)
            if (
                poll_task is not None
                and not poll_task.done()
                and int(getattr(self, "_poll_interval", 0) or 0) > FAST_OCCUPANCY_POLL_S
                and self._has_fast_occupancy_targets()
            ):
                self._restart_polling()
        return want

    def _retry_pin(self, did: str) -> None:
        name = self.pending_pins.get(did)
        if name is not None and self._router_pin(did, name, quiet=True):
            self.pins[did] = name
            del self.pending_pins[did]

    def _router_pin(self, did: str, name: str | None, *, quiet: bool = False) -> bool:
        pin = getattr(self.stack.router, "pin", None)
        if not callable(pin):
            return False
        try:
            # Pin by path name so multi-instance paths (e.g. "gateway_root#2") stay distinct.
            pin(did, name or None)
            return True
        except ValueError:
            if not quiet:
                _LOG.info("path pin for one device waits until its path can reach it")
            return False
        except Exception as e:
            _LOG.warning("router pin for one device failed: %s", type(e).__name__)
            return False

    def can_pin(self) -> bool:
        return callable(getattr(self.stack.router, "pin", None))

    # -------------------------------------------------------------- control

    def value(self, did: str, siid: int, piid: int) -> Any:
        hub = self.hub
        cv = getattr(hub, "cached_value", None)
        if cv is not None and "cached" not in getattr(hub, "__dict__", {}):
            return cv(did, siid, piid)
        pv = hub.cached(sa.prop_key(did, siid, piid))
        return None if pv is None else pv.value

    def available(self, did: str) -> bool:
        healer = getattr(self, "mesh_self_healer", None)
        if healer is not None and healer.is_pending_reset_did(did):
            return False
        info = self.hub.device(did)
        if info is None:
            return False
        # Passive BLE beacons (blt.*) and proxy devices (proxy.*) do not keep persistent cloud/hub
        # sessions; keep them available alongside RestoreEntity so automations do not break on
        # transient unavailable states.
        return info.online is not False or did.startswith(("blt.", "proxy."))

    def value_list(self, did: str, siid: int, piid: int) -> list[tuple[Any, str]]:
        spec = self.hub.spec_for(did)
        p = spec.prop(siid, piid) if spec is not None else None
        if p is None:
            return []
        return [(i.value, i.description) for i in p.value_list]

    async def async_set(self, did: str, values: Mapping[tuple[int, int], Any]) -> None:
        from unihome.core.types import is_write_ok

        try:
            res = await self.hub.set_props(did, dict(values))
        except Exception as e:
            raise HomeAssistantError(f"UniHome: set failed on {did}: {e}") from e
        bad = [r for r in res if not is_write_ok(getattr(r, "code", 0))]
        self._notify_props_batch(did, tuple(values))
        if not bad and res:
            reads = getattr(getattr(self, "supervisor", None), "reads", None)
            note = getattr(reads, "note_push", None)
            if callable(note):
                note(did)
        if bad or not res:
            code = bad[0].code if bad else -1
            raise HomeAssistantError(f"UniHome: device {did} rejected the write (code {code})")

    async def async_action(self, did: str, siid: int, aiid: int, params: tuple = ()) -> Any:
        try:
            return await self.hub.action(did, siid, aiid, params)
        except Exception as e:
            raise HomeAssistantError(f"UniHome: action {siid}.{aiid} failed on {did}: {e}") from e

    # ---------------------------------------------------------------- areas

    def _parent_device_id(self, info: Any, _seen: set[str] | None = None) -> str | None:
        p_did = getattr(info, "parent_did", None)
        if not p_did or p_did == info.did or p_did in self.excluded or self.hub.device(p_did) is None:
            return None
        from homeassistant.helpers import device_registry as dr

        dev_reg = dr.async_get(self.hass)
        parent_entry = self._lookup_ha_device(dev_reg, p_did)
        if parent_entry is None:
            seen = (_seen or set()) | {info.did}
            if p_did not in seen:
                parent = self.hub.device(p_did)
                if parent is not None:
                    parent_entry = self.async_register_device(parent, _seen=seen)
        return getattr(parent_entry, "id", None)

    def _device_reg_fields(self, info: Any) -> tuple[str, str | None, str, str | None, str | None, str | None]:
        raw_mfg = (getattr(info, "extra", None) or {}).get("manufacturer")
        mfg = str(raw_mfg).strip() if raw_mfg and str(raw_mfg).strip() else manufacturer(info.model)
        pname = self.product_name(info.model)
        dev_model = f"{pname} ({info.model})" if pname and info.model and pname != info.model else (info.model or None)
        eff_name = info.name or info.model or info.did
        return eff_name, dev_model, mfg, sw_version(info), room_of(info), getattr(info, "parent_did", None)

    def _device_info_kwargs(
        self,
        info: Any,
        _seen: set[str] | None = None,
        _fields: tuple[str, str | None, str, str | None, str | None, str | None] | None = None,
    ) -> dict[str, Any]:
        """Build kwargs for HA's ``DeviceInfo`` and ``async_get_or_create``."""
        eff_name, dev_model, mfg, sw, room, _parent_did = (
            _fields if _fields is not None else self._device_reg_fields(info)
        )
        kw: dict[str, Any] = {
            "identifiers": {(DOMAIN, info.did)},
            "name": eff_name,
            "model": dev_model,
            "manufacturer": mfg,
            "configuration_url": _CONFIGURATION_URL,
        }
        if sw:
            kw["sw_version"] = sw
        if room:
            kw["suggested_area"] = room
        via_id = self._parent_device_id(info, _seen=_seen)
        if via_id:
            kw["via_device_id"] = via_id
        return kw

    def device_info(self, info: Any, _seen: set[str] | None = None) -> Any:
        """Build the HA DeviceInfo entry for ``info``."""
        from homeassistant.helpers.device_registry import DeviceInfo

        return DeviceInfo(**self._device_info_kwargs(info, _seen=_seen))

    def _inherited_entity_area_id(self, device_id: str) -> str | None:
        try:
            from homeassistant.helpers import entity_registry as er

            ent_reg = er.async_get(self.hass)
            entries_fn = getattr(er, "async_entries_for_device", None)
            if ent_reg is None or not callable(entries_fn):
                return None
            try:
                entries = entries_fn(ent_reg, device_id, include_disabled_entities=True)
            except TypeError:
                entries = entries_fn(ent_reg, device_id)
        except Exception:
            return None
        fallback: str | None = None
        for entry in entries or ():
            aid = getattr(entry, "area_id", None)
            if isinstance(aid, str) and aid.strip():
                if getattr(entry, "disabled_by", None) is None:
                    return aid
                if fallback is None:
                    fallback = aid
        return fallback

    def _migrate_legacy_homeconnect_device(self, dev_reg: Any, info: Any) -> Any:
        """Migrate a MAC/IP-keyed ``homeconnect:`` HA device and its entities in place to ``info.did``."""
        cands: list[str] = []
        mac_col = _util.norm_mac_colon(getattr(info, "mac", "") or "")
        if mac_col:
            cands.append(f"homeconnect:{mac_col}")
        ip_s = str(getattr(info, "ip", "") or "").strip()
        if ip_s:
            cands.append(f"homeconnect:{ip_s}")
        for legacy_did in cands:
            if not legacy_did or legacy_did == info.did or legacy_did in self.hub.devices:
                continue
            legacy_dev = self._lookup_ha_device(dev_reg, legacy_did)
            if legacy_dev is None:
                continue
            upd_dev = getattr(dev_reg, "async_update_device", None)
            if not callable(upd_dev):
                continue
            ent_reg = self._ent_reg_lookup()
            if ent_reg is not None and callable(getattr(ent_reg, "async_update_entity", None)):
                try:
                    from homeassistant.helpers import entity_registry as er

                    entries = er.async_entries_for_device(ent_reg, legacy_dev.id, include_disabled_entities=True)
                except Exception:
                    entries = ()
                old_pfx = f"{legacy_did}_"
                new_pfx = f"{info.did}_"
                for ent in entries or ():
                    if getattr(ent, "platform", None) != DOMAIN:
                        continue
                    uid = str(getattr(ent, "unique_id", "") or "")
                    if not uid.startswith(old_pfx):
                        continue
                    new_uid = new_pfx + uid[len(old_pfx):]
                    if hasattr(ent_reg, "async_get_entity_id") and ent_reg.async_get_entity_id(
                        getattr(ent, "domain", ""), DOMAIN, new_uid
                    ):
                        continue
                    with contextlib.suppress(Exception):
                        ent_reg.async_update_entity(ent.entity_id, new_unique_id=new_uid)
            idents = set(getattr(legacy_dev, "identifiers", ()) or ())
            new_idents = {
                (info.did if (isinstance(item, (tuple, list)) and len(item) >= 2 and item[0] == DOMAIN and item[1] == legacy_did) else item)
                if not (isinstance(item, (tuple, list)) and len(item) >= 2 and item[0] == DOMAIN and item[1] == legacy_did)
                else (DOMAIN, info.did, *item[2:])
                for item in idents
            }
            new_idents.add((DOMAIN, info.did))
            with contextlib.suppress(Exception):
                migrated = upd_dev(legacy_dev.id, new_identifiers=new_idents)
                self._invalidate_reg_cache()
                return migrated or legacy_dev
        return None

    def _get_external_reg_index(
        self, dev_reg: Any
    ) -> tuple[dict[str, list[tuple[int, Any]]], dict[str, list[tuple[int, Any]]], dict[str, list[tuple[int, Any]]]] | None:
        devices_map = getattr(dev_reg, "devices", None)
        if not isinstance(devices_map, Mapping):
            return None
        if getattr(self, "_unsubs", None):
            fp: Any = (id(dev_reg), "gen", int(getattr(self, "_ext_reg_gen", 0)))
        else:
            fp = (
                id(dev_reg),
                tuple(
                    (
                        id(d),
                        getattr(d, "area_id", None),
                        getattr(d, "name_by_user", None),
                        getattr(d, "disabled_by", None),
                    )
                    for d in _util.iter_device_entries(dev_reg)
                    if not any(
                        isinstance(i, (tuple, list)) and len(i) >= 2 and i[0] == DOMAIN
                        for i in (getattr(d, "identifiers", ()) or ())
                    )
                ),
            )
        if getattr(self, "_ext_reg_idx_fp", None) == fp:
            cached_idx = getattr(self, "_ext_reg_idx", None)
            if cached_idx is not None:
                return cached_idx
        by_ident: dict[str, list[tuple[int, Any]]] = {}
        by_mac: dict[str, list[tuple[int, Any]]] = {}
        by_vib: dict[str, list[tuple[int, Any]]] = {}
        for ord_idx, d in enumerate(_util.iter_device_entries(dev_reg)):
            pairs = [
                (item[0], item[1])
                for item in (getattr(d, "identifiers", ()) or ())
                if isinstance(item, (tuple, list)) and len(item) >= 2
            ]
            if any(ns == DOMAIN for ns, _ in pairs):
                continue
            item_entry = (ord_idx, d)
            for _ns, ident in pairs:
                ident_low = str(ident or "").strip().lower()
                if not ident_low:
                    continue
                by_ident.setdefault(ident_low, []).append(item_entry)
                norm_i = ident_low.replace(":", "").replace("-", "")
                if norm_i != ident_low:
                    by_ident.setdefault(norm_i, []).append(item_entry)
            for conn in getattr(d, "connections", ()) or ():
                if isinstance(conn, (tuple, list)) and len(conn) >= 2 and conn[0] == "mac":
                    cmac = _util.norm_mac_colon(str(conn[1] or ""))
                    if cmac:
                        by_mac.setdefault(cmac, []).append(item_entry)
            d_mod = str(getattr(d, "model", None) or "").strip().lower()
            if len(d_mod) >= 4:
                by_vib.setdefault(d_mod, []).append(item_entry)
        idx = (by_ident, by_mac, by_vib)
        self._ext_reg_idx = idx
        self._ext_reg_idx_fp = fp
        return idx

    def _find_matching_external_ha_device(self, dev_reg: Any, info: Any) -> Any:
        """Find an external non-UniHome HA device matching *info* by identifier, MAC, or 1:1 VIB."""
        extra = getattr(info, "extra", None) or {}
        want_ids: set[str] = set()
        want_ha_id = ""
        if isinstance(extra, Mapping) and extra.get("ha_id"):
            raw_ha = str(extra["ha_id"]).strip().lower()
            if raw_ha:
                want_ha_id = raw_ha
                want_ids.add(raw_ha)
                want_ids.add(raw_ha.replace(":", "").replace("-", ""))
        if ":" in info.did:
            suf = info.did.split(":", 1)[1].strip()
            suf_low = suf.lower()
            if suf_low:
                want_ids.add(suf_low)
                want_ids.add(suf_low.replace(":", "").replace("-", ""))
                if not want_ha_id and not _util.norm_mac_colon(suf) and "." not in suf and ":" not in suf:
                    want_ha_id = suf_low
        want_mac = _util.norm_mac_colon(getattr(info, "mac", "") or "")
        if not want_mac and ":" in info.did:
            want_mac = _util.norm_mac_colon(info.did.split(":", 1)[1].strip())
        want_vib = str(extra.get("vib") or "").strip().lower() if isinstance(extra, Mapping) else ""
        if want_vib in ("hc", "lan", ""):
            want_vib = ""
        if not want_ids and not want_mac and len(want_vib) < 4:
            return None
        if not want_ids and len(want_vib) < 4 and want_mac:
            get_devs = getattr(dev_reg, "async_get_devices", None)
            if callable(get_devs):
                try:
                    cands = get_devs(connections={("mac", want_mac)})
                except TypeError:
                    cands = None
                if cands is not None:
                    for d in cands:
                        if getattr(d, "disabled_by", None) is not None:
                            continue
                        if any(
                            isinstance(item, (tuple, list)) and len(item) >= 2 and item[0] == DOMAIN
                            for item in (getattr(d, "identifiers", ()) or ())
                        ):
                            continue
                        return d
                    return None
        want_mfg = str(extra.get("manufacturer") or "").strip().lower() if isinstance(extra, Mapping) else ""

        vib_matches: list[Any] = []
        ext_idx = self._get_external_reg_index(dev_reg)
        if ext_idx is not None:
            by_ident, by_mac, by_vib = ext_idx
            direct_hits: list[tuple[int, Any]] = []
            for wid in want_ids:
                for pair in by_ident.get(wid, ()):
                    if getattr(pair[1], "disabled_by", None) is None:
                        direct_hits.append(pair)
            if want_mac:
                for pair in by_mac.get(want_mac, ()):
                    if getattr(pair[1], "disabled_by", None) is None:
                        direct_hits.append(pair)
            if direct_hits:
                return min(direct_hits, key=lambda pair: pair[0])[1]
            if want_vib and len(want_vib) >= 4:
                for _, d in by_vib.get(want_vib, ()):
                    if getattr(d, "disabled_by", None) is not None:
                        continue
                    d_mfg = str(getattr(d, "manufacturer", None) or "").strip().lower()
                    if not want_mfg or not d_mfg or d_mfg == want_mfg:
                        vib_matches.append(d)
        else:
            for d in _util.iter_device_entries(dev_reg):
                if getattr(d, "disabled_by", None) is not None:
                    continue
                pairs = [
                    (item[0], item[1])
                    for item in (getattr(d, "identifiers", ()) or ())
                    if isinstance(item, (tuple, list)) and len(item) >= 2
                ]
                if any(ns == DOMAIN for ns, _ in pairs):
                    continue
                for _ns, ident in pairs:
                    ident_low = str(ident or "").strip().lower()
                    if not ident_low:
                        continue
                    if ident_low in want_ids or ident_low.replace(":", "").replace("-", "") in want_ids:
                        return d
                if want_mac:
                    for conn in getattr(d, "connections", ()) or ():
                        if isinstance(conn, (tuple, list)) and len(conn) >= 2 and conn[0] == "mac":
                            if _util.norm_mac_colon(str(conn[1] or "")) == want_mac:
                                return d
                if want_vib and len(want_vib) >= 4:
                    d_mod = str(getattr(d, "model", None) or "").strip().lower()
                    d_mfg = str(getattr(d, "manufacturer", None) or "").strip().lower()
                    if d_mod == want_vib and (not want_mfg or not d_mfg or d_mfg == want_mfg):
                        vib_matches.append(d)

        if len(vib_matches) != 1:
            return None
        cand = vib_matches[0]
        if want_vib:
            native_vib_count = 0
            for hub_dev in (getattr(self.hub, "devices", None) or {}).values():
                h_extra = getattr(hub_dev, "extra", None)
                h_vib = str(h_extra.get("vib") or "").strip().lower() if isinstance(h_extra, Mapping) else ""
                if not h_vib:
                    h_mod = str(getattr(hub_dev, "model", None) or "").strip().lower()
                    if "." in h_mod:
                        h_vib = h_mod.rsplit(".", 1)[-1].strip()
                if h_vib == want_vib:
                    native_vib_count += 1
                    if native_vib_count > 1:
                        return None
        if want_mac:
            for conn in getattr(cand, "connections", ()) or ():
                if isinstance(conn, (tuple, list)) and len(conn) >= 2 and conn[0] == "mac":
                    cand_mac = _util.norm_mac_colon(str(conn[1] or ""))
                    if cand_mac and cand_mac != want_mac:
                        return None
        if want_ha_id:
            for item in getattr(cand, "identifiers", ()) or ():
                if not isinstance(item, (tuple, list)) or len(item) < 2:
                    continue
                ident_s = str(item[1] or "").strip()
                ident_low = ident_s.lower()
                if (
                    ident_low
                    and not _util.norm_mac_colon(ident_s)
                    and "." not in ident_s
                    and ":" not in ident_s
                    and ident_low not in want_ids
                    and ident_low.replace(":", "").replace("-", "") not in want_ids
                ):
                    return None
        return cand

    @callback
    def async_register_device(self, info: Any, _seen: set[str] | None = None) -> Any:
        """Create / update the HA device; the cloud room becomes its area if it has none."""
        from homeassistant.helpers import area_registry as ar
        from homeassistant.helpers import device_registry as dr
        from unihome.core.hub import is_placeholder_model, is_placeholder_name

        dev_reg = dr.async_get(self.hass)
        if info.parent_did and info.parent_did != info.did and info.parent_did not in self.excluded:
            parent = self.hub.device(info.parent_did)
            seen = (_seen or set()) | {info.did}
            if parent is not None and info.parent_did not in seen and self._lookup_ha_device(dev_reg, parent.did) is None:
                self.async_register_device(parent, _seen=seen)
        existing = self._lookup_ha_device(dev_reg, info.did)
        if existing is None and getattr(info, "protocol", None) == "homeconnect":
            existing = self._migrate_legacy_homeconnect_device(dev_reg, info)
        if existing is not None:
            # Never let a fast-connecting local transport's placeholder ("BLE 2038", "miot.ble.2038")
            # clobber an existing real name/model in HA's persistent device registry;
            # hydrate the in-memory Hub info instead until cloud/hub sends an updated real value.
            if (
                existing.name
                and not is_placeholder_name(existing.name, did=info.did, model=existing.model or "")
                and is_placeholder_name(info.name, did=info.did, model=info.model)
            ):
                info.name = existing.name
            if (
                existing.model
                and not is_placeholder_model(existing.model)
                and is_placeholder_model(info.model)
            ):
                ex_m = existing.model
                if ex_m.endswith(")") and " (" in ex_m:
                    inner = ex_m.rsplit(" (", 1)[-1][:-1].strip()
                    if "." in inner and " " not in inner:
                        ex_m = inner
                info.model = ex_m
        fields = self._device_reg_fields(info)
        eff_name, dev_model, mfg, sw, room, parent_did = fields
        entry_id = self.entry.entry_id
        sig = (entry_id, eff_name, dev_model, mfg, sw, room, parent_did)
        sig_cache = getattr(self, "_dev_reg_sig", None)
        if sig_cache is None:
            sig_cache = self._dev_reg_sig = {}
        cached_hit = existing is not None and sig_cache.get(info.did) == sig
        if cached_hit and getattr(existing, "area_id", None):
            return existing
        if cached_hit:
            dev = existing
        else:
            kw = self._device_info_kwargs(info, _seen=_seen, _fields=fields)
            kw.pop("suggested_area", None)
            dev = dev_reg.async_get_or_create(config_entry_id=entry_id, **kw)
            if (
                dev is not None
                and getattr(dev, "id", None)
                and self._did_to_dev_id is not None
                and self._reg_idx_src is dev_reg
            ):
                devices_map = getattr(dev_reg, "devices", None)
                if isinstance(devices_map, Mapping):
                    self._did_to_dev_id[info.did] = dev.id
                    self._reg_idx_fp = (len(devices_map), next(reversed(devices_map), None) if devices_map else None)
        if dev is not None and (not dev.area_id or not getattr(dev, "name_by_user", None)):
            ext_dev = self._find_matching_external_ha_device(dev_reg, info)
            if ext_dev is not None:
                upd: dict[str, Any] = {}
                if not dev.area_id and getattr(ext_dev, "area_id", None):
                    upd["area_id"] = ext_dev.area_id
                if not getattr(dev, "name_by_user", None) and getattr(ext_dev, "name_by_user", None):
                    upd["name_by_user"] = ext_dev.name_by_user
                if upd and callable(getattr(dev_reg, "async_update_device", None)):
                    dev = dev_reg.async_update_device(dev.id, **upd) or dev
        if dev is not None and not dev.area_id:
            if room:
                area = ar.async_get(self.hass).async_get_or_create(room)
                dev = dev_reg.async_update_device(dev.id, area_id=area.id) or dev
            else:
                ent_area_id = self._inherited_entity_area_id(dev.id)
                if ent_area_id:
                    dev = dev_reg.async_update_device(dev.id, area_id=ent_area_id) or dev
                elif getattr(self, "entry", None) is not None and self.option("auto_assign_ble_mesh_room", True):
                    from .core.proximity_room import resolve_nearest_ble_mesh_room

                    inferred = resolve_nearest_ble_mesh_room(self, info)
                    if inferred is not None:
                        inf_room, inf_home, _why = inferred
                        area = ar.async_get(self.hass).async_get_or_create(inf_room)
                        dev = dev_reg.async_update_device(dev.id, area_id=area.id) or dev
                        if isinstance(getattr(info, "extra", None), dict):
                            info.extra["room"] = inf_room
                            if inf_home:
                                info.extra.setdefault("home", inf_home)
                        acct = getattr(self, "account", None)
                        if acct is not None and callable(getattr(acct, "async_record_device_room", None)):
                            with contextlib.suppress(RuntimeError):
                                asyncio.get_running_loop()
                                self._spawn(acct.async_record_device_room(info.did, inf_room, inf_home))
        if dev is not None and getattr(dev, "id", None):
            children_fn = getattr(self.hub, "children", None)
            if callable(children_fn):
                upd_fn = getattr(dev_reg, "async_update_device", None)
                mgr = getattr(self, "manager", None)
                dinfo_cache = getattr(mgr, "_dinfo", None) if mgr is not None else None
                dev_info_cache = getattr(mgr, "_dev_info", None) if mgr is not None else None
                for child in children_fn(info.did) or ():
                    if child.did == info.did or child.did in self.excluded:
                        continue
                    child_dev = self._lookup_ha_device(dev_reg, child.did)
                    if child_dev is not None and not getattr(child_dev, "via_device_id", None) and callable(upd_fn):
                        upd_fn(child_dev.id, via_device_id=dev.id)
                    if isinstance(dinfo_cache, dict):
                        dinfo_cache.pop(child.did, None)
                    if isinstance(dev_info_cache, dict):
                        dev_info_cache.pop(child.did, None)
        if dev is not None:
            sig_cache[info.did] = sig
        return dev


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
    global _INTEGRATION_VERSION
    if _INTEGRATION_VERSION is not None:
        return _INTEGRATION_VERSION
    import json
    from pathlib import Path

    try:
        _INTEGRATION_VERSION = str(json.loads((Path(__file__).parent / "manifest.json").read_text())["version"])
    except Exception:
        _INTEGRATION_VERSION = "0"
    return _INTEGRATION_VERSION


def reset_integration_version() -> None:
    """Clear the cached manifest version so in-place upgrades pick up new files on reload."""
    global _INTEGRATION_VERSION
    _INTEGRATION_VERSION = None


def get_device_by_did(dev_reg: Any, did: str, config_entry_id: str | None = None) -> Any:
    """Resolve a HA DeviceEntry for ``(DOMAIN, did)`` by identifier."""
    return _util.get_device_by_did(dev_reg, did, config_entry_id)


def room_of(info: Any) -> str | None:
    extra = getattr(info, "extra", None) or {}
    room = extra.get("room") or extra.get("room_name")
    return str(room) if room else None


_FW_KEYS = ("fw_version", "cloud_fw_version", "fw_ver", "firmware_version", "firmware")


def version_key(v: str) -> tuple[int, ...]:
    """``"1.4.1_0012"`` -> ``(1, 4, 1, 12)`` for ordering firmware versions."""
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
