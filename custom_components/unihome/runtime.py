"""Per-config-entry runtime: owns the stack, fans bus pushes out to entities and the panel."""
from __future__ import annotations

import asyncio
import collections
import copy
import logging
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from . import badge as bdg
from . import display as disp
from . import filters as flt
from . import stack_adapter as sa
from .const import DOMAIN, LOG_BUFFER, PANEL_URL_PATH, PUSH_COALESCE_S, merged_options
from .entity import EntityManager
from .redact import scrub
from .supervisor import ISSUE_LOGIN, Supervisor

HISTORY = 60                 # latency samples kept per path (panel sparkline)
SAMPLE_S = 10.0              # how often a latency sample is taken while the panel is open

_LOG = logging.getLogger(__name__)

DeviceCb = Callable[[str, Any], None]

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
        row = {"ts": record.created, "level": record.levelname.lower(), "logger": record.name, "msg": msg[:500]}
        self.records.append(row)
        for cb in tuple(self.listeners):
            try:
                cb(row)
            except Exception:
                pass


def _trim_all_caches(loader: Any) -> None:
    """Release spec, customize, market catalog, and miio2miot caches."""
    trim = getattr(loader, "trim_caches", None)
    if callable(trim):
        try:
            trim()
        except Exception:
            pass
    try:
        from unihome.core.customizes.store import clear_shipped_cache

        clear_shipped_cache()
    except Exception:
        pass
    try:
        from unihome.core.customizes import miio2miot

        miio2miot._data.cache_clear()
    except Exception:
        pass


class UniHomeRuntime:
    def __init__(self, hass: HomeAssistant, entry: Any, stack: Any, bus: Any, account: Any = None,
                 wizard: Any = None) -> None:
        self.hass = hass
        self.entry = entry
        self.stack = stack
        self.bus = bus
        self.hub = stack.hub
        self.account = account
        if wizard is None:
            from .wizard import RootWizard

            wizard = RootWizard(lambda: list(self.hub.devices.values()))
        self.wizard = wizard
        self._refreshed: set[str] = set()
        self._refreshing: set[str] = set()
        self._refresh_failed_at: dict[str, float] = {}
        self.pending_region: str | None = None    # region of a running cloud login
        self.reload_scheduled = False
        self._poll_task: asyncio.Task | None = None
        self._poll_interval: int = 0
        self._poll_backoff: dict[str, tuple[int, float]] = {}
        self.manager = EntityManager(self)
        self._scene_adder: Callable[[list[Any]], None] | None = None
        self._scene_entities: dict[str, Any] = {}
        self.logs = LogBuffer()
        self.excluded: set[str] = set()          # dids dropped by the import filters
        self.filters: dict[str, Any] = flt.default_filters()
        self.started = time.time()
        self._listeners: dict[str, list[DeviceCb]] = {}
        self._unsubs: list[Callable[[], None]] = []
        self._panel_subs: list[Callable[[dict[str, Any]], None]] = []
        self._dirty: set[str] = set()
        self._flush_handle: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task] = set()
        self._init_sem = asyncio.Semaphore(6)
        self.applied_options: dict[str, Any] = dict(entry.options)
        self.pins: dict[str, str] = {}
        self.pending_pins: dict[str, str] = {}   # stored pins whose path cannot reach yet
        self.latency_history: dict[str, collections.deque[float]] = {}
        self._sample_handle: asyncio.TimerHandle | None = None
        self._trim_handle: asyncio.TimerHandle | None = None
        self.last_seen: dict[str, float] = {}     # did -> wall time of its last push (link stats)
        self.supervisor = Supervisor(self, DOMAIN)
        self.reauth_started = False
        self.filters = flt.stored(entry.options)
        from unihome.platforms.esphome import EspHomeManager

        esp_opt = self.option("esphome") or {}
        self.esphome = EspHomeManager(
            idle_ttl_s=float(esp_opt.get("idle_ttl_s") or 120.0),
            persistent=bool(esp_opt.get("persistent", True)),
        )
        from .esphome_bridge import EspHomeHaBridge

        self.esphome_bridge = EspHomeHaBridge(self)
        from .sgcc_hub import SgccHub

        self.sgcc = SgccHub(hass, self)
        from unihome.core.customizes.store import set_user_customizes

        set_user_customizes(self.option("customizes") or {})
        from .device_notices import DeviceNotices

        self.notices = DeviceNotices(self)        # device added / removed notices (R8 wire3)

    @property
    def options(self) -> dict[str, Any]:
        return merged_options(dict(self.entry.options))

    # perf3: ``merged_options`` deep-copies every default; entity setup asked for it twice per
    # device. ``option()`` keeps one merged view and rebuilds it only when the stored options
    # differ from the snapshot it was built from (so in-place edits are seen as well).
    _opt_raw: dict[str, Any] | None = None
    _opt_merged: dict[str, Any] | None = None

    def option(self, key: str, default: Any = None) -> Any:
        """``self.options.get(key, default)`` from the cached merged view. Containers come back
        as copies, so a caller can never change the cache."""
        raw = self.entry.options
        if self._opt_raw is None or self._opt_merged is None or raw != self._opt_raw:
            self._opt_raw = copy.deepcopy(dict(raw))
            self._opt_merged = merged_options(self._opt_raw)
        v = self._opt_merged.get(key, default)
        return copy.deepcopy(v) if isinstance(v, (dict, list, set)) else v

    def is_esphome_enabled(self) -> bool:
        """Return True unless built-in ESPHome integration is explicitly disabled."""
        return bool((self.option("esphome") or {}).get("enabled", True))

    # -------------------------------------------------------------- wiring

    def start(self) -> None:
        prop, event, avail, devices = sa.bus_topics()
        self._unsubs += [
            self.bus.subscribe(devices, self.notices.on_devices),
            self.bus.subscribe(devices, self._on_devices_refresh),
            self.bus.subscribe(prop, self._on_prop),
            self.bus.subscribe(event, self._on_event),
            self.bus.subscribe(avail, self._on_avail),
            self.hub.on_device(self._on_device),
        ]
        for name in ("unihome", "custom_components.unihome"):
            logging.getLogger(name).addHandler(self.logs)
        if self.account is not None:
            self.account.on_auth_error = self._on_auth_error
            self.account.on_auth_ok = self._on_auth_ok
        self.supervisor.start()
        self.sgcc.start()
        self._spawn(self.notices.async_start())
        if self.is_esphome_enabled():
            self._spawn(self._async_start_esphome())

    async def _async_start_esphome(self) -> None:
        if not self.is_esphome_enabled():
            return
        from .ecosystems import async_sync_esphome_specs

        try:
            try:
                from homeassistant.components import zeroconf as ha_zc

                zc = await ha_zc.async_get_instance(self.hass)
                self.esphome.set_zeroconf_instance(zc)
            except Exception:
                pass
            esp_opt = self.option("esphome") or {}
            await async_sync_esphome_specs(
                self.hass,
                self.esphome,
                yaml_dir=str(esp_opt.get("yaml_dir") or ""),
                options=self.options,
            )
            for nid in self.esphome.node_ids():
                self.esphome_bridge.sync_node_entities(nid, only_domain="update")
            if self.esphome.persistent:
                await self.esphome.start_persistent()
            await self.esphome_bridge.async_refresh_versions()
        except Exception as err:
            _LOG.warning("ESPHome startup failed: %s", err)

    # ------------------------------------------------------------ cloud auth

    @callback
    def _on_auth_error(self, exc: BaseException) -> None:
        """The cloud rejected the saved session: repair issue + HA reauth (QR). Local paths keep going."""
        # Backlog P0-1: a rejected session starts a reauth; the user scans a QR code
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

    @callback
    def _on_auth_ok(self) -> None:
        self.reauth_started = False
        self.supervisor.issues.clear(ISSUE_LOGIN)
        self._spawn(self.async_cloud_resumed())

    async def async_cloud_resumed(self) -> int:
        """A fresh session is in place: add cloud paths that were missing, refresh the cloud ones."""
        try:
            await sa.maybe_await(self.stack.rescan())
        except Exception as e:
            _LOG.warning("rescan after cloud login failed: %s", type(e).__name__)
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
        interval = int(self.options.get("poll_interval") or 0)
        self._poll_interval = interval
        if interval > 0 and self._poll_task is None:
            bg = getattr(self.hass, "async_create_background_task", None)
            if callable(bg):
                self._poll_task = bg(self._poll_loop(interval), name="unihome_poll")
            else:
                self._poll_task = self.hass.async_create_task(self._poll_loop(interval))

    async def _poll_loop(self, interval: int) -> None:
        while True:
            await asyncio.sleep(interval)
            await self.async_poll_once()

    async def async_poll_once(self) -> int:
        push: set[str] = set()
        per_device: dict[str, Any] = {}     # kind -> transport with per-device push (miio LAN sub)
        for t in self.stack.transports:
            if not getattr(t, "supports_push", False):
                continue
            if callable(getattr(t, "has_push", None)):
                per_device[sa.kind_str(t.kind)] = t
            else:
                push.add(sa.kind_str(t.kind))
        fresh = getattr(getattr(self.stack, "router", None), "push_sources", None)
        poll_backoff = getattr(self, "_poll_backoff", None)
        if poll_backoff is None:
            poll_backoff = self._poll_backoff = {}
        poll_interval = int(getattr(self, "_poll_interval", 0) or 0)
        now = time.monotonic()
        eligible: list[str] = []
        for did in list(self.hub.devices):
            srcs = {sa.kind_str(s) for s in self.hub.sources(did)}
            if not srcs or srcs & push or did in self.excluded:
                continue
            if any(per_device[k].has_push(did) for k in srcs & per_device.keys()):
                continue      # LAN push live for this device; polling resumes if it lapses
            if callable(fresh) and self._pushed_recently(fresh, did):
                continue      # e.g. BLE or a second hub pushed it within push_fresh_s
            backoff = poll_backoff.get(did)
            if backoff is not None and now < backoff[1]:
                continue
            eligible.append(did)
        if not eligible:
            return 0

        sem = asyncio.Semaphore(4)

        async def _poll_one(did: str) -> int:
            async with sem:
                try:
                    await self.hub.refresh(did)
                except Exception as e:
                    _LOG.debug("poll of %s failed: %s", did, type(e).__name__)
                    prev = poll_backoff.get(did)
                    fails = (prev[0] if prev is not None else 0) + 1
                    base = max(15.0, float(poll_interval or 60))
                    delay = min(1800.0, base * (2 ** min(fails - 1, 5)))
                    poll_backoff[did] = (fails, time.monotonic() + delay)
                    return 0
                poll_backoff.pop(did, None)
                return 1

        results = await asyncio.gather(*(_poll_one(did) for did in eligible))
        return sum(results)

    @staticmethod
    def _pushed_recently(fresh: Any, did: str) -> bool:
        try:
            return bool(fresh(did))
        except Exception:
            return False

    async def async_stop(self) -> None:
        self.supervisor.stop()
        self.supervisor.issues.clear_all()
        if self.account is not None:
            self.account.on_auth_error = None
            self.account.on_auth_ok = None
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs.clear()
        for name in ("unihome", "custom_components.unihome"):
            logging.getLogger(name).removeHandler(self.logs)
        if self._flush_handle is not None:
            self._flush_handle.cancel()
        if self._sample_handle is not None:
            self._sample_handle.cancel()
            self._sample_handle = None
        if self._trim_handle is not None:
            self._trim_handle.cancel()
            self._trim_handle = None
        if self._poll_task is not None:
            self._poll_task.cancel()
            self._poll_task = None
        self._poll_backoff.clear()
        try:
            await self.notices.async_stop()
        except Exception:
            _LOG.debug("device notices did not stop cleanly")
        try:
            self.esphome_bridge.close()
        except Exception:
            _LOG.debug("esphome bridge did not close cleanly")
        try:
            await self.esphome.async_close()
        except Exception:
            _LOG.debug("esphome manager did not stop cleanly")
        try:
            await self.sgcc.async_close()
        except Exception:
            _LOG.debug("sgcc hub did not stop cleanly")
        for t in tuple(self._tasks):
            t.cancel()
        try:
            await sa.maybe_await(self.stack.stop())
        finally:
            close = getattr(self.account, "async_close", None)
            if callable(close):
                await close()

    def _spawn(self, coro: Any) -> None:
        t = self.hass.async_create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def _schedule_memory_trim(self, delay_s: float = 45.0) -> None:
        if self._trim_handle is not None:
            self._trim_handle.cancel()
            self._trim_handle = None
        loop = getattr(self.hass, "loop", None)
        if loop is not None:
            self._trim_handle = loop.call_later(delay_s, self._trim_memory)

    @callback
    def _trim_memory(self) -> None:
        self._trim_handle = None
        loader = getattr(self.hub, "specs", None)
        exec_job = getattr(self.hass, "async_add_executor_job", None)
        if callable(exec_job):
            fut = exec_job(lambda: _trim_all_caches(loader))
            if hasattr(fut, "add_done_callback"):
                fut.add_done_callback(lambda f: None if f.cancelled() else f.exception())
        else:
            try:
                _trim_all_caches(loader)
            except Exception:
                pass

    async def async_add_all(self) -> int:
        n = 0
        for did in list(self.hub.devices):
            n += await self.async_add_device(did, force_retry=True)
        self._schedule_memory_trim()
        return n

    # ------------------------------------------------------------ names (P0-10)

    @property
    def language(self) -> str:
        """Language for entity names: HA's own language (Settings > System > General)."""
        lang = getattr(getattr(self.hass, "config", None), "language", None)
        return str(lang or "en")

    async def localize(self, did: str, descs: list[Any]) -> list[Any]:
        """Entity names in the user's language; English (the spec text) when a key is missing."""
        lang = self.language
        loader = getattr(self.hub, "specs", None)
        spec = self.hub.spec_for(did)
        if not descs or spec is None or lang.lower().startswith("en") or not hasattr(loader, "translations"):
            return descs
        try:
            tr = await loader.translations(spec.type, lang)
        except Exception as e:
            _LOG.debug("no translations for %s: %s", did, type(e).__name__)
            tr = {}
        from unihome.core.spec_i18n import localize

        return localize(spec, descs, tr or {}, lang=lang)

    # ------------------------------------------------------------ display options (P1-11)
    # Backlog P1-11: binary sensor as text/bool, cover dead zone and reverse, set per entity
    # and applied without a reload.

    def display(self, unique_id: str, platform: str) -> dict[str, Any]:
        return disp.effective(platform, disp.stored(self.entry.options).get(unique_id))

    def display_row(self, did: str, desc: Any) -> dict[str, Any] | None:
        platform = sa.kind_str(desc.platform)
        if platform not in disp.DEFAULTS:
            return None
        key = desc.key.removesuffix(disp.TEXT_SUFFIX) if desc.options.get("binary_text") else desc.key
        if desc.options.get("binary_text") and any(
                d.key == key for d in self.manager.descs.get(did, ())):
            return None                       # "both": the binary row carries the options
        return self.display(f"{did}_{key}", platform)

    def apply_display(self, did: str, descs: list[Any]) -> list[Any]:
        """Add the text twin of binary sensors shown as text; drop the binary one for ``text``."""
        import copy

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
        rebuild: set[str] = set()
        repaint: set[str] = set()
        for uid in changed:
            for did in self.manager.descs:
                if uid.startswith(f"{did}_"):
                    if (old.get(uid) or {}).get("binary") != (new.get(uid) or {}).get("binary"):
                        rebuild.add(did)
                    else:
                        repaint.add(did)
        for did in sorted(rebuild):
            await self._rebuild_entities(did)
        for did in sorted(repaint - rebuild):
            self._notify(did, "prop", None)
        return len(rebuild | repaint)

    # ------------------------------------------------------------ refresh spec (P1-12)

    async def async_refresh_spec(self, dids: list[str] | None = None) -> dict[str, Any]:
        """Re-fetch the spec (and its translations) for some or all devices, then rebuild their
        entities. Keys are spec iids, so unique ids stay the same; entities whose element left
        the spec are removed from the entity registry."""
        # Backlog P1-12: refresh spec from the panel or a service, one or all devices
        loader = getattr(self.hub, "specs", None)
        try:
            await sa.async_reload_spec_patches(loader)       # P1-3: edited patch files count on refresh
        except Exception as e:
            _LOG.warning("spec patches could not be reloaded: %s", type(e).__name__)
        targets = [d for d in (dids or list(self.hub.devices)) if self.hub.device(d) is not None
                   and d not in self.excluded]
        done_urns: dict[str, Any] = {}
        failed: list[str] = []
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
        self.panel_push("devices", self.devices_payload())
        return {"devices": rebuilt, "entities": entities, "failed": failed, "specs": len(done_urns)}

    async def async_apply_customizes(self, rules: dict[str, Any]) -> int:
        """Apply user per-model customizes rules live and rebuild matching devices."""
        from unihome.core.customizes.store import set_user_customizes

        set_user_customizes(rules)
        models = {str(k).partition(":")[0] for k in rules}
        rebuilt = 0
        for did in list(self.hub.devices):
            if did in self.excluded:
                continue
            info = self.hub.device(did)
            if info is not None and (not models or info.model in models or any(
                any(ch in m for ch in "*?[") for m in models
            )):
                await self._rebuild_entities(did)
                rebuilt += 1
        self.panel_push("devices", self.devices_payload())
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

    def load_filters(self) -> dict[str, Any]:
        """Read ``filters`` from the entry options and recompute the excluded set."""
        self.filters = flt.stored(self.entry.options)
        self.excluded = set(self.hub.devices) - flt.included(self.hub.devices.values(), self.filters)
        return self.filters

    def _judge(self, did: str) -> bool:
        """True when the filters drop ``did`` (keeps :attr:`excluded` in step)."""
        info = self.hub.device(did)
        if info is None:
            return False
        out = did not in flt.included([info], self.filters)
        if out:
            self.excluded.add(did)
        else:
            self.excluded.discard(did)
        return out

    async def async_apply_filters(self) -> dict[str, int]:
        """Apply changed filters live: drop newly excluded devices, add newly included ones."""
        before = set(self.excluded)
        self.load_filters()
        dropped = 0
        for did in sorted(self.excluded - before):
            dropped += await self.async_drop_device(did)
        added = 0
        for did in sorted(before - self.excluded):
            if self.hub.device(did) is not None:
                await self.async_add_device(did)
                added += 1
        if dropped or added:
            self.panel_push("devices", self.devices_payload())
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
        dev_reg = dr.async_get(self.hass)
        dev = dev_reg.async_get_device(identifiers={(DOMAIN, did)})
        if dev is not None:
            rm = getattr(dev_reg, "async_remove_device", None)
            if callable(rm):
                rm(dev.id)
            n = max(n, 1)
        return n

    async def async_add_device(self, did: str, *, force_retry: bool = False) -> int:
        """Device registry entry (room -> area), its entities, one initial read."""
        info = self.hub.device(did)
        if info is None:
            return 0
        if self._judge(did):
            if did in self.manager.descs:     # was included, a new room/home moved it out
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
        return n

    async def _initial_refresh(self, did: str) -> None:
        ok = False
        try:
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
        key = getattr(pv, "key", None)
        if key is None or getattr(pv, "code", 0) != 0:
            return
        poll_backoff = getattr(self, "_poll_backoff", None)
        if poll_backoff is not None:
            poll_backoff.pop(key.did, None)
        self.supervisor.reads.note_push(key.did)
        self.last_seen[key.did] = time.time()
        # call_soon: the core Hub may be subscribed after us; let it store first
        self.hass.loop.call_soon(self._notify, key.did, "prop", (key.siid, key.piid))

    @callback
    def _on_event(self, ev: Any) -> None:
        did = getattr(ev, "did", None)
        if did is None or not self.supervisor.events.admit(ev):
            return
        self.supervisor.reads.note_push(did)
        self.last_seen[did] = time.time()
        self._notify(did, "event", ev)

    @callback
    def _on_avail(self, payload: Any) -> None:
        try:
            did = payload[0]
        except (TypeError, IndexError):
            return
        online = len(payload) > 1 and payload[1] is True
        if online:
            poll_backoff = getattr(self, "_poll_backoff", None)
            if poll_backoff is not None:
                poll_backoff.pop(did, None)
            if did in self.pending_pins:
                self.hass.loop.call_soon(self._retry_pin, did)
            if (
                did not in self._refreshed
                and did not in self._refreshing
                and did not in self.excluded
                and self.hub.spec_for(did) is not None
            ):
                self._refreshing.add(did)
                self._spawn(self._initial_refresh(did))
        self.hass.loop.call_soon(self._notify, did, "avail", None)

    @callback
    def _on_devices_refresh(self, payload: Any) -> None:
        if not isinstance(payload, tuple) or len(payload) < 2:
            return
        _source, infos = payload[0], payload[1]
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
        # Backlog P0-5: an excluded device is not added and gets no entity updates
        if info.did in self.pending_pins:
            self.hass.loop.call_soon(self._retry_pin, info.did)
        self._spawn(self.async_add_device(info.did))
        self._notify(info.did, "device", None)

    def subscribe(self, did: str, cb: DeviceCb) -> Callable[[], None]:
        self._listeners.setdefault(did, []).append(cb)

        def _unsub() -> None:
            lst = self._listeners.get(did, [])
            if cb in lst:
                lst.remove(cb)

        return _unsub

    def _notify(self, did: str, kind: str, payload: Any) -> None:
        if did in self.excluded:
            return
        for cb in tuple(self._listeners.get(did, ())):
            try:
                cb(kind, payload)
            except Exception:
                _LOG.exception("entity update failed for %s", did)
        if self._panel_subs:
            self._dirty.add(did)
            if self._flush_handle is None:
                self._flush_handle = self.hass.loop.call_later(PUSH_COALESCE_S, self._flush_panel)

    # ---------------------------------------------------------------- panel

    def panel_subscribe(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Push ``{event, data}`` messages (docs/ui.md, ``unihome/subscribe``) to ``cb``."""
        self._panel_subs.append(cb)
        loop = getattr(self.hass, "loop", None)

        def log_cb(row: dict[str, Any]) -> None:
            payload = {"event": "log", "data": row}
            if loop is not None:
                try:
                    if asyncio.get_running_loop() is loop:
                        cb(payload)
                        return
                except RuntimeError:
                    pass
                loop.call_soon_threadsafe(cb, payload)
                return
            cb(payload)

        self.logs.listeners.append(log_cb)
        if self._sample_handle is None:
            self._sample_handle = self.hass.loop.call_later(SAMPLE_S, self._sample)

        def _unsub() -> None:
            if cb in self._panel_subs:
                self._panel_subs.remove(cb)
            if log_cb in self.logs.listeners:
                self.logs.listeners.remove(log_cb)

        return _unsub

    def panel_push(self, event: str, data: Any) -> None:
        msg = {"event": event, "data": data}
        for cb in tuple(self._panel_subs):
            try:
                cb(msg)
            except Exception:
                _LOG.debug("panel push failed")

    @callback
    def _flush_panel(self) -> None:
        self._flush_handle = None
        dids, self._dirty = self._dirty, set()
        for did in sorted(dids):
            if self.hub.device(did) is None:
                self.panel_push("device", {"did": did, "removed": True})
            else:
                self.panel_push("device", self.device_payload(did))

    def sample_latency(self) -> list[tuple[str, float]]:
        """Record one p50 sample per path; returns what was recorded."""
        out = []
        for row in self.transport_rows():
            v = row.get("rtt_ms")
            if v is None:
                continue
            h = self.latency_history.setdefault(row["name"], collections.deque(maxlen=HISTORY))
            h.append(round(float(v), 2))
            out.append((row["name"], h[-1]))
        return out

    @callback
    def _sample(self) -> None:
        self._sample_handle = None
        if not self._panel_subs:
            return
        for name, v in self.sample_latency():
            self.panel_push("latency", {"path": name, "p50_ms": v})
        self.panel_push("status", {"counts": self.counts(), "transports": self.transport_rows()})
        self._sample_handle = self.hass.loop.call_later(SAMPLE_S, self._sample)

    # ------------------------------------------------------------ panel data

    def _router_transports(self) -> list[tuple[str, Any]]:
        router = self.stack.router
        name_of = getattr(router, "name_of", None)
        out = []
        for t in getattr(self.stack, "transports", None) or []:
            try:
                name = name_of(t) if callable(name_of) else sa.kind_str(t.kind)
            except Exception:
                name = sa.kind_str(t.kind)
            out.append((name, t))
        return out

    def counts(self) -> dict[str, int]:
        devs = list(self.hub.devices.values())
        online = sum(1 for d in devs if self.available(d.did))
        return {"devices": len(devs), "online": online, "offline": len(devs) - online,
                "entities": len(self.manager.known)}

    def transport_rows(self) -> list[dict[str, Any]]:
        """``status.transports``: one row per router path, plus decision rows for paths not built."""
        decisions = {r["kind"]: r for r in sa.health_rows(self.stack)}
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        dids = list(self.hub.devices)
        for name, t in self._router_transports():
            kind = sa.kind_str(t.kind)
            seen.add(kind)
            h = getattr(t, "health", None)
            d = decisions.get(kind, {})
            try:
                n = sum(1 for did in dids if t.can_reach(did))
                if n == 0 and hasattr(t, "watched"):
                    n = len(t.watched or ())
            except Exception:
                n = 0
            connected = bool(getattr(h, "connected", False))
            raw_state = str(getattr(h, "state", "") or "")
            if connected and raw_state in ("", "idle"):
                raw_state = "connected"
            rows.append({
                "name": name, "label": name, "kind": kind,
                "state": raw_state or ("connected" if connected else "idle"),
                "connected": connected,
                "rtt_ms": getattr(h, "rtt_ms_ewma", None),
                "errors": int(getattr(h, "errors", 0) or 0),
                "last_error": str(getattr(h, "last_error", "") or "")[:200],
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
            rows.append({"name": kind, "label": kind, "kind": kind,
                         "state": "disabled" if d.get("enabled") is False else (d.get("state") or "idle"),
                         "connected": False, "rtt_ms": None, "errors": 0,
                         "last_error": str(d.get("error") or "")[:200], "devices": 0, "push": False,
                         "enabled": d.get("enabled"), "source": d.get("source"), "reason": d.get("reason", ""),
                         "built": False})
        return rows

    def cloud_payload(self) -> dict[str, Any]:
        acc = self.account
        summ = acc.summary() if acc is not None else {}
        region = summ.get("region") or self.options["cloud_region"]
        methods = acc.methods(self.options["cloud_region"]) if acc is not None and hasattr(acc, "methods") else []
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
        xh = {"found": xr is not None, "name": "xiaomihub", "host": opts["xiaomihub"].get("host") or "",
              "state": xr["state"] if xr else "searching",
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
        gw_rows = built.get("gateway_root") or []
        gateways = []
        for i, g in enumerate(opts.get("gateways") or []):
            r = gw_rows[i] if i < len(gw_rows) else {}
            model = next((d.model for d in self.hub.devices.values() if d.ip == g.get("host") and d.model), "")
            gateways.append({"host": g.get("host"), "name": g.get("model_class") or g.get("host"),
                             "model": model, "rooted": True, "state": r.get("state") or "idle",
                             "devices": r.get("devices")})
        from .aqara import hub_rows

        aqara = hub_rows(opts, list(getattr(self.stack, "platforms", None) or []))
        central_hosts = [
            {"host": str(h.get("host") or ""), "port": int(h.get("port") or 18883),
             "name": str(h.get("name") or "")}
            for h in opts.get("central_hosts") or []
            if isinstance(h, Mapping) and h.get("host")
        ]
        return {
            "xiaomihub": xh,
            "central": central,
            "central_hosts": central_hosts,
            "central_ssh": self.central_ssh_payload(opts),
            "gateways": gateways,
            "aqara": aqara,
        }

    def status_payload(self) -> dict[str, Any]:
        """``unihome/status`` (docs/ui.md)."""
        rows = self.transport_rows()
        if not self.latency_history:
            self.sample_latency()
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
        }

    def rooms(self) -> list[str]:
        rooms = {r for r in (self.account.summary().get("rooms") or [])} if self.account is not None else set()
        rooms |= {r for r in (room_of(d) for d in self.hub.devices.values()) if r}
        return sorted(rooms)

    def devices_payload(self) -> dict[str, Any]:
        dids = list(self.hub.devices)
        routes = self._routes_batch(dids)
        transports = self._router_transports()
        manual_keys = {k.upper() for k in (self.option("ble_bindkeys") or {})}
        return {
            "devices": [
                self.device_payload(d, _route=routes.get(d), _transports=transports, _manual_keys=manual_keys)
                for d in dids
            ],
            "rooms": self.rooms(),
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
        if info.protocol not in ("ble", "mesh") and not info.mac:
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
        if info.protocol in ("ble", "mesh"):
            return "missing", None
        return None

    def device_payload(
        self,
        did: str,
        *,
        _route: Mapping[str, Any] | None = None,
        _transports: list[tuple[str, Any]] | None = None,
        _manual_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        """One ``unihome/devices`` row (docs/ui.md). Never carries tokens or keys."""
        info = self.hub.device(did)
        route = dict(_route) if _route is not None else self.route(did)
        metrics = self.path_metrics(did)
        paths = []
        for name, t in (_transports if _transports is not None else self._router_transports()):
            try:
                if not t.can_reach(did):
                    continue
            except Exception:
                continue
            m = metrics.get(name) or {}
            p50 = m.get("p50_ms")
            if p50 is None:
                p50 = getattr(getattr(t, "health", None), "rtt_ms_ewma", None)
            paths.append({"name": name, "kind": sa.kind_str(t.kind), "p50_ms": p50,
                          "available": bool(getattr(getattr(t, "health", None), "connected", False))
                          and m.get("circuit") != "open"})
        pinned = route.get("pinned", self.pins.get(did))
        ent_rows = self.manager.entity_rows(did)
        grp_counts = {"control": 0, "sensor": 0, "config": 0, "diagnostic": 0}
        for er in ent_rows:
            ec = er.get("entity_category")
            if ec in ("config", "diagnostic"):
                grp_counts[ec] += 1
            elif er.get("platform") in ("sensor", "binary_sensor"):
                grp_counts["sensor"] += 1
            else:
                grp_counts["control"] += 1
        primary = next((er for er in ent_rows if er.get("primary")), ent_rows[0] if ent_rows else None)
        dev_cat = (primary.get("platform") if primary else None) or ("gateway" if "gateway" in (info.model or "") else "other")
        row: dict[str, Any] = {
            "did": did,
            "name": info.name or info.model or did,
            "model": info.model,
            "room": room_of(info),
            "protocol": info.protocol,
            "online": self.available(did),
            "parent_did": info.parent_did,
            "category": dev_cat,
            "entity_groups": grp_counts,
            "path": route.get("path") or (paths[0]["name"] if paths else None),
            "kind": route.get("kind") or (paths[0]["kind"] if paths else None),
            "p50_ms": route.get("p50_ms"),
            "p95_ms": route.get("p95_ms"),
            "circuit": route.get("circuit"),
            "fallbacks": list(route.get("fallbacks") or [p["name"] for p in paths[1:]]),
            "pinned": pinned or None,
            "paths": paths,
            "sources": sorted(sa.kind_str(s) for s in self.hub.sources(did)),
            "entities": ent_rows,
            "excluded": did in self.excluded,
        }
        if info.ip:
            row["ip"] = info.ip
        if info.mac:
            row["mac"] = info.mac.upper()
        if info.urn:
            row["urn"] = info.urn
        sw = sw_version(info)
        if sw:
            row["fw_version"] = sw
        from unihome.core.spec import spec_page_url

        surl = spec_page_url(info.model, info.urn)
        if surl:
            row["spec_url"] = surl
        row["badge"] = bdg.route_badge(row, self.explain(did))
        bk = self._bindkey(info, _manual_keys=_manual_keys)
        if bk is not None:
            row["bindkey"] = bk[0]
            if bk[1]:
                row["bindkey_source"] = bk[1]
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
        pending and is applied when the device shows up or comes online (R6 t-e2e)."""
        want = {str(k): str(v) for k, v in (self.options.get("pins") or {}).items() if v}
        for did in set(self.pins) - set(want):
            self._router_pin(did, None)
        applied: dict[str, str] = {}
        for did, name in want.items():
            if self.pins.get(did) == name or self._router_pin(did, name):
                applied[did] = name
        self.pins = applied
        self.pending_pins = {d: n for d, n in want.items() if d not in applied}
        return want

    def _retry_pin(self, did: str) -> None:
        name = self.pending_pins.get(did)
        if name is not None and self._router_pin(did, name, quiet=True):
            self.pins[did] = name
            del self.pending_pins[did]

    def path_kind(self, name: str) -> Any:
        for n, t in self._router_transports():
            if n == name:
                return t.kind
        return None

    def _router_pin(self, did: str, name: str | None, *, quiet: bool = False) -> bool:
        pin = getattr(self.stack.router, "pin", None)
        if not callable(pin):
            return False
        try:
            # by path name: "gateway_root#2" is the second rooted gateway, not the first one
            # of its kind (R6 t-e2e: pinning by kind always picked the first instance)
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
        pv = self.hub.cached(sa.prop_key(did, siid, piid))
        return None if pv is None else pv.value

    def available(self, did: str) -> bool:
        info = self.hub.device(did)
        if info is None:
            return False
        # Passive BLE beacons (blt.*) do not keep persistent cloud/hub sessions;
        # keep them available alongside RestoreEntity so flood/smoke/contact automations
        # do not break on transient unavailable states.
        return info.online is not False or did.startswith("blt.")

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
        self._notify(did, "prop", None)
        if bad or not res:
            code = bad[0].code if bad else -1
            raise HomeAssistantError(f"UniHome: device {did} rejected the write (code {code})")

    async def async_action(self, did: str, siid: int, aiid: int, params: tuple = ()) -> Any:
        try:
            return await self.hub.action(did, siid, aiid, params)
        except Exception as e:
            raise HomeAssistantError(f"UniHome: action {siid}.{aiid} failed on {did}: {e}") from e

    # ---------------------------------------------------------------- areas

    def device_info(self, info: Any) -> dict[str, Any]:
        from homeassistant.helpers.device_registry import DeviceInfo

        kw: dict[str, Any] = {
            "identifiers": {(DOMAIN, info.did)},
            "name": info.name or info.model or info.did,
            "model": info.model or None,
            "manufacturer": manufacturer(info.model),
            "configuration_url": f"homeassistant://{PANEL_URL_PATH}",
        }
        sw = sw_version(info)
        if sw:
            kw["sw_version"] = sw
        room = room_of(info)
        if room:
            kw["suggested_area"] = room
        if (info.parent_did and info.parent_did not in self.excluded
                and self.hub.device(info.parent_did) is not None):
            kw["via_device"] = (DOMAIN, info.parent_did)
        return DeviceInfo(**kw)

    @callback
    def async_register_device(self, info: Any) -> Any:
        """Create / update the HA device; the cloud room becomes its area if it has none."""
        from homeassistant.helpers import area_registry as ar
        from homeassistant.helpers import device_registry as dr
        from unihome.core.hub import is_placeholder_model, is_placeholder_name

        dev_reg = dr.async_get(self.hass)
        if info.parent_did and info.parent_did != info.did and info.parent_did not in self.excluded:
            parent = self.hub.device(info.parent_did)
            if parent is not None and dev_reg.async_get_device(identifiers={(DOMAIN, parent.did)}) is None:
                self.async_register_device(parent)
        existing = dev_reg.async_get_device(identifiers={(DOMAIN, info.did)})
        if existing is not None:
            # Never let a fast-connecting local transport's placeholder ("BLE 2038", "miot.ble.2038")
            # clobber a previously synced real name/model in HA's persistent device registry;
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
                info.model = existing.model
        kw = dict(self.device_info(info))
        kw.pop("suggested_area", None)
        dev = dev_reg.async_get_or_create(config_entry_id=self.entry.entry_id, **kw)
        room = room_of(info)
        if room and dev is not None and not dev.area_id:
            area = ar.async_get(self.hass).async_get_or_create(room)
            dev_reg.async_update_device(dev.id, area_id=area.id)
        return dev

    async def async_sync_area(self, info: Any) -> None:
        self.async_register_device(info)


_PRIORITY = {k: i for i, k in enumerate(
    ("xiaomihub", "gateway_root", "central_mips", "miio_lan", "cloud_mqtt", "cloud_http"))}


def _host_of(t: Any) -> str:
    """The host a path talks to, when it has exactly one (central hub, gateway)."""
    cfg = getattr(t, "config", None)
    host = getattr(cfg, "host", None) or (getattr(t, "endpoint", None) or (None,))[0]
    return str(host) if isinstance(host, str) else ""


def sources_by_priority(sources: list[str]) -> list[str]:
    return sorted(sources, key=lambda s: _PRIORITY.get(s, 99))


def _safe(fn: Any) -> Any:
    if not callable(fn):
        return None
    try:
        return fn()
    except Exception as e:
        return {"error": type(e).__name__}


_INTEGRATION_VERSION: str | None = None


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


def room_of(info: Any) -> str | None:
    extra = getattr(info, "extra", None) or {}
    room = extra.get("room") or extra.get("room_name")
    return str(room) if room else None


_FW_KEYS = ("fw_version", "cloud_fw_version", "fw_ver", "firmware_version", "firmware")


def version_key(v: str) -> tuple[int, ...]:
    """``"1.4.1_0012"`` -> ``(1, 4, 1, 12)`` for ordering firmware versions."""
    return tuple(int(x) for x in re.findall(r"\d+", v)[:8])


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
    vendor = (model or "").split(".", 1)[0]
    return {"lumi": "Aqara", "yeelink": "Yeelight", "zhimi": "Smartmi", "chuangmi": "Chuangmi",
            "roborock": "Roborock", "dreame": "Dreame", "dmaker": "Dmaker"}.get(vendor, "Xiaomi")
