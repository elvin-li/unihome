"""Localization, cloud stats, display options, spec refresh, filters, and bus dispatch."""
from __future__ import annotations



import contextlib
import copy
import logging
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from homeassistant.core import callback

from ..const import DOMAIN, PUSH_COALESCE_S
from ..core import display as disp
from ..core import filters as flt
from ..core import proximity_room as _proximity_room
from ..core import stack_adapter as sa
from ..core import vrf_poll as _vrf_poll
from ..entity import effective_platform
from . import _base


class CatalogFiltersBusMixin:
    _LOCAL_BOOT_WAIT_WINDOW_S = 10.0
    _NON_XIAOMI_LOCAL_PREFIXES = (
        "haier:", "gree:", "midea:", "daikin:", "broadlink:", "tuya:", "homeconnect:",
        "tplink:", "shelly:", "yeelight:", "wiz:", "hue:", "sgcc:", "csg:", "esphome:",
    )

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
                _base.rt._LOG.debug("no translations for %s: %s", did, type(e).__name__)
                tr = {}
            from unihome.core.spec_i18n import localize

            descs = localize(spec, descs, tr or {}, lang=lang)
        if lang.lower().startswith("zh"):
            out: list[Any] = []
            for d in descs:
                if d.name in _base.rt._ZH_EXTRA:
                    nd = copy.copy(d)
                    nd.name = _base.rt._ZH_EXTRA[d.name]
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
            if loop is not None:
                handle = getattr(self, "_cloud_stat_handle", None)
                next_at = float(getattr(self, "_cloud_stat_next_at", 0.0) or 0.0)
                now_mono = _base.rt.time.monotonic()
                if handle is None or (next_at - now_mono) > 5.0:
                    if handle is not None:
                        handle.cancel()
                    self._cloud_stat_next_at = now_mono + 2.0
                    self._cloud_stat_handle = loop.call_later(2.0, self._schedule_cloud_stats)
    def _schedule_cloud_stats(self) -> None:
        self._cloud_stat_handle = None
        self._cloud_stat_next_at = 0.0
        if getattr(self, "_stopped", False):
            return
        specs = getattr(self, "_cloud_stat_specs", None) or {}
        if not specs:
            return
        self._spawn(self.async_refresh_cloud_stats())
        loop = getattr(self.hass, "loop", None)
        if loop is not None:
            self._cloud_stat_next_at = _base.rt.time.monotonic() + 900.0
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
        from unihome.net import jsonwire as _json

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
        stat_dates = getattr(self, "_cloud_stat_dates", None)
        if stat_dates is None:
            stat_dates = self._cloud_stat_dates = {}
        cur_ymd = (today_ymd.year, today_ymd.month, today_ymd.day)
        updated = 0
        for did in list(dids or specs):
            spec_tup = specs.get(did)
            if spec_tup is None:
                continue
            stat_key, stat_type, ratio = spec_tup
            rows: list[dict[str, Any]] = []
            got_ok = False
            for dtype in (stat_type, "stat_day" if stat_type != "stat_day" else "stat_day_v3"):
                try:
                    res = await api.get_statistics(did, stat_key, data_type=dtype, time_start=t_start, time_end=t_end, limit=31)
                    got_ok = True
                    rows = list(res) if res else []
                except Exception as err:
                    _base.rt._LOG.debug("cloud statistics fetch failed for %s (%s): %s", did, dtype, err)
                    rows = []
                if rows:
                    break
            if not got_ok:
                prev_ymd = stat_dates.get(did)
                cur = stats_store.get(did)
                if cur is not None and prev_ymd is not None and prev_ymd != cur_ymd:
                    changed = False
                    if cur.get("power_cost_today", 0.0) != 0.0:
                        cur["power_cost_today"] = 0.0
                        changed = True
                    if prev_ymd[:2] != cur_ymd[:2] and cur.get("power_cost_month", 0.0) != 0.0:
                        cur["power_cost_month"] = 0.0
                        changed = True
                    stat_dates[did] = cur_ymd
                    if changed:
                        self._notify(did, "cloud_stat", None)
                continue
            if not rows:
                cur = stats_store.setdefault(did, {})
                cur["power_cost_month"] = 0.0
                cur["power_cost_today"] = 0.0
                stat_dates[did] = cur_ymd
                updated += 1
                self._notify(did, "cloud_stat", None)
                continue
            today_val = 0.0
            month_sum = 0.0
            seen_today = False
            for row in rows:
                val = _parse_val(row.get("value"))
                ts = row.get("time")
                if val is None:
                    continue
                ts_num: float | None = None
                if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                    ts_num = float(ts)
                elif isinstance(ts, str):
                    with contextlib.suppress(ValueError):
                        ts_num = float(ts.strip())
                if ts_num is not None and math.isfinite(ts_num):
                    dt_row = _dt.datetime.fromtimestamp(ts_num, tz=now_dt.tzinfo).date()
                    if dt_row.year == today_ymd.year and dt_row.month == today_ymd.month:
                        month_sum += val * ratio
                    if dt_row == today_ymd:
                        today_val = val * ratio
                        seen_today = True
                else:
                    month_sum += val * ratio
            cur = stats_store.setdefault(did, {})
            cur["power_cost_month"] = round(month_sum, 3)
            cur["power_cost_today"] = round(today_val, 3) if seen_today else 0.0
            stat_dates[did] = cur_ymd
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
        if platform not in disp.DEFAULTS and platform not in disp.OPTIONAL_DEFAULTS:
            return None
        opts = desc.options
        is_btext = bool(opts.get("binary_text")) if opts else False
        key = desc.key.removesuffix(disp.TEXT_SUFFIX) if is_btext else desc.key
        if is_btext and any(d.key == key for d in self.manager.descs.get(did, ())):
            return None                       # "both": the binary row carries the options
        if "display" not in self.__dict__:
            raw = (self.entry.options or {}).get("display")
            base = disp.DEFAULTS.get(platform) or disp.OPTIONAL_DEFAULTS[platform]
            if not isinstance(raw, Mapping) or not raw:
                return dict(base)
            body = raw.get(f"{did}_{key}")
            if not isinstance(body, Mapping) or not body:
                return dict(base)
            return disp.effective(platform, body)
        return self.display(f"{did}_{key}", platform)
    def apply_display(self, did: str, descs: list[Any]) -> list[Any]:
        """Add binary-text twins and apply per-switch ``expose_as_light`` / ``invert`` display options."""
        if "display" not in self.__dict__:
            raw = (self.entry.options or {}).get("display")
            if not isinstance(raw, Mapping) or not raw:
                return descs
        out: list[Any] = []
        for d in descs:
            plat = sa.kind_str(d.platform)
            if plat == "switch":
                cfg = self.display(f"{did}_{d.key}", "switch")
                exp = bool(cfg.get("expose_as_light"))
                inv = bool(cfg.get("invert"))
                if exp or inv:
                    nd = copy.copy(d)
                    nd.options = {**(d.options or {}), "expose_as_light": exp, "invert": inv}
                    out.append(nd)
                else:
                    out.append(d)
                continue
            if plat != "binary_sensor":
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
            old_u = old.get(uid) or {}
            new_u = new.get(uid) or {}
            if (
                old_u.get("binary") != new_u.get("binary")
                or bool(old_u.get("expose_as_light")) != bool(new_u.get("expose_as_light"))
            ):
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
        is_shadow_fn = getattr(self, "_is_esphome_shadow_device", None)
        live_map = {
            d: True
            for d in dids
            if (d_info := hub_dev(d)) is not None
            and d not in self.excluded
            and not (callable(is_shadow_fn) and is_shadow_fn(d, d_info))
        }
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
                if did not in self.excluded and did.startswith(
                    ("esphome:", "video_", "group.uh_", "ha_", "ha_ent:")
                ):
                    self._bridged_ha_cache.pop(did, None)
                    items.append(self._missing_device_payload(did))
                else:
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
            await sa.async_reload_spec_patches(loader)       # reload edited patch & miio2miot files on refresh
        except Exception as e:
            _base.rt._LOG.warning("spec patches could not be reloaded: %s", type(e).__name__)
        for tr in getattr(getattr(self, "stack", None), "transports", None) or ():
            refresh_hints = getattr(tr, "async_refresh_model_hints", None)
            if callable(refresh_hints):
                with contextlib.suppress(Exception):
                    await refresh_hints()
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
            if getattr(self, "_stopped", False):
                break
            info = self.hub.device(did)
            if info is None:
                continue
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
                _base.rt._LOG.warning("spec refresh failed for one device: %s", type(e).__name__)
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
        self._invalidate_vrf_group_cache()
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
        self._invalidate_vrf_group_cache(did)
        locks = getattr(self.manager, "_did_add_locks", None)
        locked_add = getattr(self.manager, "_async_add_device_locked", None)
        if isinstance(locks, dict) and callable(locked_add):
            lock = locks.get(did)
            if lock is None:
                lock = locks[did] = _base.rt.asyncio.Lock()
            async with lock:
                return await self._rebuild_entities_inner(did, add_fn=locked_add)
        return await self._rebuild_entities_inner(did, add_fn=self.manager.async_add_device)
    async def _rebuild_entities_inner(self, did: str, *, add_fn: Callable[[str], Any]) -> int:
        old = {d.key: effective_platform(d) for d in self.manager.descs.get(did, ())}
        for ent in self.manager.forget(did):
            remove = getattr(ent, "async_remove", None)
            if callable(remove):
                try:
                    await remove(force_remove=True)
                except Exception:
                    _base.rt._LOG.debug("entity removal during spec refresh failed")
        n = await add_fn(did)
        new = {d.key: effective_platform(d) for d in self.manager.descs.get(did, ())}
        gone = {k: p for k, p in old.items() if p and (k not in new or new[k] != p)}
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
        self._compiled_filters = _base.rt._compile_filter_obj(self.filters)
        self.excluded = set(self.hub.devices) - flt.included(self.hub.devices.values(), self.filters)
        is_shadow_fn = getattr(self, "_is_esphome_shadow_device", None)
        if callable(is_shadow_fn):
            for did, info in list(self.hub.devices.items()):
                if is_shadow_fn(did, info):
                    self.excluded.add(did)
        bo: set[str] = set()
        raw_f = self.entry.options.get("filters")
        for src in (
            raw_f.get("bridge_only") if isinstance(raw_f, Mapping) else None,
            self.entry.options.get("bridge_only"),
        ):
            if isinstance(src, (list, tuple, set, frozenset)):
                for item in src:
                    if isinstance(item, (str, int)) and not isinstance(item, bool):
                        s = str(item).strip()
                        if s and s not in self.excluded:
                            bo.add(s)
        self.bridge_only = bo
        if getattr(self, "bridge_only_eids", None):
            for stale_did in list(self.bridge_only_eids):
                if stale_did not in bo:
                    self.bridge_only_eids.pop(stale_did, None)
        if sync:
            self._sync_exclusions_soon()
        return self.filters
    def _sync_exclusions_soon(self) -> None:
        try:
            _base.rt.asyncio.get_running_loop()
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
                    _base.rt._LOG.debug("transport %s set_excluded failed", _name)
    def _judge(self, did: str) -> bool:
        """True when the filters drop ``did`` (keeps :attr:`excluded` in step)."""
        info = self.hub.device(did)
        if info is None:
            return False
        is_shadow_fn = getattr(self, "_is_esphome_shadow_device", None)
        if callable(is_shadow_fn) and is_shadow_fn(did, info):
            self.excluded.add(did)
            return True
        cf = getattr(self, "_compiled_filters", None)
        if cf is None or getattr(self, "_compiled_filters_src", None) is not self.filters:
            self._compiled_filters_src = self.filters
            cf = self._compiled_filters = _base.rt._compile_filter_obj(self.filters)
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
        before_bo = set(getattr(self, "bridge_only", ()))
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
        entering_bo = sorted((self.bridge_only - before_bo) - self.excluded)
        leaving_bo = sorted((before_bo - self.bridge_only) - self.excluded)
        for did in entering_bo:
            if self.hub.device(did) is not None:
                had_objs = any(
                    getattr(e, "did", None) == did for e in (getattr(self.manager, "objects", None) or {}).values()
                )
                await self._rebuild_entities(did)
                if had_objs:
                    dropped += 1
        for did in leaving_bo:
            if self.hub.device(did) is not None:
                await self._rebuild_entities(did)
                added += 1
        bo_changed = before_bo != self.bridge_only
        if bo_changed and self.attached_smartcore is not None:
            refresh_sc = getattr(self.attached_smartcore, "async_refresh_snapshots", None)
            if callable(refresh_sc):
                await refresh_sc()
        if self._has_panel_subs() and (dropped or added or before != self.excluded or bo_changed):
            affected = list(dict.fromkeys([*newly_excluded, *newly_included, *entering_bo, *leaving_bo]))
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

    async def async_drop_device(self, did: str, *, keep_hub_device: bool = True) -> int:
        """Remove the HA device and entities of an excluded (or cloud-deleted) device."""
        from homeassistant.helpers import device_registry as dr

        self._drop_vrf_device(did)
        n = 0
        for ent in self.manager.forget(did):
            n += 1
            remove = getattr(ent, "async_remove", None)
            try:
                if callable(remove):
                    await remove(force_remove=True)
            except Exception:
                _base.rt._LOG.debug("entity removal failed for one excluded device")
        coal = getattr(self, "_native_prop_coalescer", None)
        if coal is not None:
            coal.forget_device(did)
        pprops = getattr(self, "_pending_props", None)
        if isinstance(pprops, dict):
            pprops.pop(did, None)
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
        pins = getattr(self, "pins", None)
        if isinstance(pins, dict):
            pins.pop(did, None)
        pending_pins = getattr(self, "pending_pins", None)
        if pending_pins is not None:
            pending_pins.pop(did, None)
        room_handles = getattr(self, "_room_assign_handles", None)
        if isinstance(room_handles, dict):
            rh = room_handles.pop(did, None)
            if rh is not None:
                rh.cancel()
        listeners = getattr(self, "_listeners", None)
        if listeners is not None and not listeners.get(did):
            listeners.pop(did, None)
        ent_listeners = getattr(self, "_ent_listeners", None)
        if ent_listeners is not None:
            ent_listeners.pop(did, None)
        ent_prop_idx = getattr(self, "_ent_prop_idx", None)
        if ent_prop_idx is not None:
            ent_prop_idx.pop(did, None)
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
        forget_hub = getattr(getattr(self, "hub", None), "forget_device", None)
        if callable(forget_hub):
            forget_hub(did, keep_device=keep_hub_device)
        if not keep_hub_device:
            notices = getattr(self, "notices", None)
            forget_notice = getattr(notices, "forget", None) if notices is not None else None
            if callable(forget_notice):
                forget_notice(did)
            with _base.rt.contextlib.suppress(Exception):
                for _, tr in self._router_transports():
                    if _base.rt.sa.kind_str(getattr(tr, "kind", "")) != "esphome_mesh":
                        continue
                    st = getattr(tr, "state", None)
                    st_devs = getattr(st, "devices", None)
                    rm_mesh = getattr(tr, "remove_device", None)
                    if isinstance(st_devs, _base.rt.Mapping) and did in st_devs and callable(rm_mesh):
                        rm_mesh(did)
                        st._meta_dirty = True
                        st._dirty = True
                        sched = getattr(st, "_schedule_debounced_save", None)
                        if callable(sched):
                            sched()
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
        deleted_set = getattr(self, "_cloud_deleted_dids", None)
        if deleted_set and did in deleted_set:
            cloud_dids = self._authoritative_cloud_dids()
            has_local_fn = getattr(self, "_has_active_local_source", None)
            if (cloud_dids is not None and did in cloud_dids) or (
                callable(has_local_fn) and has_local_fn(did)
            ):
                deleted_set.discard(did)
            else:
                await self.async_drop_device(did, keep_hub_device=False)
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
            and (force_retry or _base.rt.time.monotonic() - self._refresh_failed_at.get(did, -999.0) >= 10.0)
        ):
            self._refreshing.add(did)
            self._spawn(self._initial_refresh(did))
        if (
            not force_retry
            and not getattr(self, "_bulk_adding", False)
            and getattr(self, "entry", None) is not None
            and self.option("auto_enable_switch_flex_mode", False)
            and did not in (self._flex_applied or ())
            and did not in (getattr(self, "_flex_inflight", None) or ())
        ):
            self.schedule_switch_flex_mode([did])
        if (
            not force_retry
            and getattr(self, "entry", None) is not None
            and self.option("auto_assign_ble_mesh_room", True)
            and not _base.rt.room_of(info)
        ):
            if _proximity_room.is_ble_or_mesh_device(info):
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
    def _active_refresh_keys(self, did: str, keys: list[Any], *, stamp_heavy: bool = True) -> list[Any]:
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
            heavy_props.update(_base.rt._ROUTER_HEAVY_PROPS)
        if not heavy_props:
            return filtered

        cached_fn = getattr(hub, "cached", None)
        heavy_read_at = getattr(self, "_heavy_read_at", None)
        if heavy_read_at is None:
            heavy_read_at = self._heavy_read_at = {}
        now = _base.rt.time.monotonic()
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
                    and (now - last_at) < _base.rt.HEAVY_PROP_TTL_S
                ):
                    continue
                if stamp_heavy:
                    heavy_read_at[hkey] = now
            out.append(k)
        return out
    def _has_pending_local_boot(self, did: str) -> bool:
        started_at = getattr(self, "_started_at", 0.0)
        if started_at <= 0.0 or (_base.rt.time.monotonic() - started_at) >= self._LOCAL_BOOT_WAIT_WINDOW_S:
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
        deadline = _base.rt.time.monotonic() + timeout
        while not getattr(self, "_stopped", False):
            remaining = deadline - _base.rt.time.monotonic()
            if remaining <= 0.0:
                break
            ev = getattr(self, "_local_ready_ev", None)
            if ev is None or ev.is_set():
                ev = _base.rt.asyncio.Event()
                self._local_ready_ev = ev
            if not self._has_pending_local_boot(did) or getattr(self, "_stopped", False):
                break
            with contextlib.suppress(TimeoutError):
                await _base.rt.asyncio.wait_for(ev.wait(), timeout=min(0.25, remaining))
    async def _initial_refresh(self, did: str) -> None:
        is_sleepy = _base.rt._is_sleepy_or_passive_device(self.hub, did)
        if is_sleepy:
            dev_fn = getattr(self.hub, "device", None)
            info = dev_fn(did) if callable(dev_fn) else None
            sources_view = getattr(self.hub, "sources_view", None)
            get_sources = sources_view if callable(sources_view) else getattr(self.hub, "sources", None)
            raw_srcs = get_sources(did) if callable(get_sources) else ()
            srcs: Iterable[Any] = raw_srcs if isinstance(raw_srcs, Iterable) else ()
            spec_fn = getattr(self.hub, "spec_for", None)
            sleepy_spec = (
                spec_fn(did)
                if did.startswith("blt.") and callable(spec_fn)
                else None
            )
            eff_sleepy_srcs = (
                self._sleepy_blt_effective_srcs(did, srcs)
                if did.startswith("blt.")
                else srcs
            )
            pollable = _base.rt._sleepy_wifi_cloud_pollable(info, eff_sleepy_srcs, sleepy_spec)
            has_push = self._has_active_verified_push(did, srcs)
            if not pollable or has_push:
                self._refreshing.discard(did)
                self._refreshed.add(did)
                self._notify(did, "prop", None)
                return
            if not self._sleepy_cloud_http_available(did):
                self._refreshing.discard(did)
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
                if is_sleepy:
                    sleepy_at = getattr(self, "_sleepy_cloud_poll_at", None)
                    if sleepy_at is None:
                        sleepy_at = self._sleepy_cloud_poll_at = {}
                    sleepy_at[did] = _base.rt.time.monotonic()
        except Exception as e:
            _base.rt._LOG.debug("initial read of %s failed: %s", did, type(e).__name__)
        finally:
            self._refreshing.discard(did)
            if not ok:
                self._refreshed.discard(did)
                self._refresh_failed_at[did] = _base.rt.time.monotonic()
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
        if _base.rt._LOG.isEnabledFor(logging.DEBUG):
            _base.rt._LOG.debug(
                "rt prop %s %d:%d=%r src=%s",
                did,
                key.siid,
                key.piid,
                getattr(pv, "value", None),
                getattr(getattr(pv, "source", None), "value", getattr(pv, "source", None)),
            )
        if self._poll_backoff:
            self._poll_backoff.pop(did, None)
        healer = getattr(self, "_mesh_self_healer", None)
        if healer is not None and getattr(healer, "_pending_reset_macs", None):
            healer.note_live_device_activity(did=did, source=sa.kind_str(getattr(pv, "source", "")))
        if did.startswith("proxy."):
            hub_ref = getattr(self, "hub", None)
            dev_fn = getattr(hub_ref, "device", None) if hub_ref is not None else None
            info = dev_fn(did) if callable(dev_fn) else None
            if _vrf_poll.is_pilot_vrf(did, info):
                tracker = self._vrf_tracker()
                core_pairs: tuple[tuple[int, int], ...] = ()
                spec_fn = getattr(hub_ref, "spec_for", None) if hub_ref is not None else None
                spec = spec_fn(did) if callable(spec_fn) else None
                if spec is not None:
                    core_pairs, _, _, _ = self._resolve_vrf_groups_cached(
                        did,
                        str(getattr(info, "model", "") or ""),
                        spec,
                        int(getattr(self, "_poll_interval", 60) or 60),
                        getattr(self, "_active_refresh_keys", None),
                    )
                if tracker.record_push(
                    did,
                    (key.siid, key.piid),
                    getattr(pv, "value", None),
                    _base.rt.time.monotonic(),
                    core_pairs=core_pairs,
                ):
                    self._cancel_vrf_confirm_timers(did)
        self.supervisor.reads.note_push(did)
        self.last_seen[did] = _base.rt.time.time()
        if len(self.last_seen) > 4096:
            devs = self.hub.devices
            coal_ref = getattr(self, "_native_prop_coalescer", None)
            for stale in [k for k in self.last_seen if k not in devs]:
                self.last_seen.pop(stale, None)
                if coal_ref is not None:
                    coal_ref.forget_device(stale)
        # call_soon: the core Hub may be subscribed after us; let it store first
        coal = getattr(self, "_native_prop_coalescer", False)
        if coal is False:
            try:
                from unihome.core.native import get_native_core

                _c_cls = getattr(get_native_core(), "NativePropDirtyCoalescer", None)
                coal = _c_cls() if callable(_c_cls) else None
            except Exception:
                coal = None
            self._native_prop_coalescer = coal
        if coal is not None:
            need_sched, _ = coal.mark_dirty(did, int(key.siid), int(key.piid))
            if (need_sched or not self._prop_notify_scheduled) and not self._prop_notify_scheduled:
                self._prop_notify_scheduled = True
                self.hass.loop.call_soon(self._drain_prop_notifies)
            return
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
        coal = getattr(self, "_native_prop_coalescer", None)
        if coal is not None:
            pprops_fb = getattr(self, "_pending_props", None)
            if self._stopped:
                coal.clear()
                if pprops_fb:
                    pprops_fb.clear()
                return
            batch = coal.drain()
            for did, pairs in batch:
                if self._stopped:
                    break
                try:
                    if len(pairs) == 1:
                        self._notify(did, "prop", pairs[0])
                    else:
                        self._notify_props_batch(did, pairs)
                except Exception:
                    _base.rt._LOG.debug("prop notify callback failed for %s", did, exc_info=True)
            if not pprops_fb:
                return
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
        self.last_seen[did] = _base.rt.time.time()
        if len(self.last_seen) > 4096:
            devs = self.hub.devices
            for stale in [k for k in self.last_seen if k not in devs]:
                self.last_seen.pop(stale, None)
        self._notify(did, "event", ev)
        if (vid := self.attached_video) is not None:
            vid.note_device_event(did)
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
            healer = getattr(self, "_mesh_self_healer", None)
            if healer is not None and getattr(healer, "_pending_reset_macs", None):
                avail_src = payload[2] if len(payload) > 2 else getattr(payload, "source", "")
                healer.note_live_device_activity(did=did, source=sa.kind_str(avail_src))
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
        now = _base.rt.time.monotonic()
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
    def _on_spec(self, did: str, _spec: Any = None) -> None:
        if getattr(self, "_stopped", False) or not did:
            return
        if getattr(self, "_initial_sync_done", True):
            self._spawn(self.async_add_device(did))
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
    def register_trigger_did(self, did: str) -> Callable[[], None]:
        """Track a device id with an active HA device trigger so push dispatch skips idle devices."""
        d = self._trigger_dids
        d[did] = d.get(did, 0) + 1
        removed = False

        def _unreg() -> None:
            nonlocal removed
            if removed:
                return
            removed = True
            cur = d.get(did, 0)
            if cur <= 1:
                d.pop(did, None)
            else:
                d[did] = cur - 1

        return _unreg
    def subscribe(self, did: str, cb: _base.rt.DeviceCb) -> Callable[[], None]:
        self._listeners[did] = (*self._listeners.get(did, ()), cb)
        return _base.rt._DidUnsub(self._listeners, did, cb)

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
        refs = getattr(ent, "_refs", None) if type(ent)._on_push is _base.rt._BASE_ENTITY_ON_PUSH else None
        if refs is not None:
            for ref in refs:
                cur_b = prop_map.get(ref)
                prop_map[ref] = (*cur_b, ent) if cur_b else (ent,)
        else:
            wild = (*wild, ent)
        ent_prop_idx[did] = (prop_map, wild)
        return _base.rt._EntUnsub(ent_listeners, ent, ent_prop_idx)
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
                                _base.rt._LOG.exception("entity update failed for %s", did)
            if wild:
                for ent in wild:
                    for pair in pair_list:
                        try:
                            ent._on_push("prop", pair)
                        except Exception:
                            _base.rt._LOG.exception("entity update failed for %s", did)
        elif ent_listeners:
            ecbs = ent_listeners.get(did)
            if ecbs:
                for ent in ecbs:
                    if type(ent)._on_push is _base.rt._BASE_ENTITY_ON_PUSH:
                        refs = ent._refs
                        matched = next((p for p in pair_list if p in refs), None)
                        if matched is not None:
                            try:
                                ent._on_push("prop", matched)
                            except Exception:
                                _base.rt._LOG.exception("entity update failed for %s", did)
                    else:
                        for pair in pair_list:
                            try:
                                ent._on_push("prop", pair)
                            except Exception:
                                _base.rt._LOG.exception("entity update failed for %s", did)
        cbs = self._listeners.get(did)
        if cbs:
            for pair in pair_list:
                for cb in cbs:
                    try:
                        cb("prop", pair)
                    except Exception:
                        _base.rt._LOG.exception("entity update failed for %s", did)
        trigger_dids = getattr(self, "_trigger_dids", None)
        if (
            trigger_dids
            and did in trigger_dids
            and self.hass is not None
            and not getattr(self.hass, "is_stopping", False)
        ):
            sig = f"{DOMAIN}_push_{did}"
            for pair in pair_list:
                with contextlib.suppress(Exception):
                    _base.rt.async_dispatcher_send(self.hass, sig, "prop", pair)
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
                    _base.rt._LOG.exception("entity update failed for %s", did)
            if wild:
                for ent in wild:
                    try:
                        ent._on_push(kind, payload)
                    except Exception:
                        _base.rt._LOG.exception("entity update failed for %s", did)
        elif ent_listeners:
            ecbs = ent_listeners.get(did)
            if ecbs:
                if len(ecbs) == 1:
                    ent = ecbs[0]
                    if not (is_prop and type(ent)._on_push is _base.rt._BASE_ENTITY_ON_PUSH and payload not in ent._refs):
                        try:
                            ent._on_push(kind, payload)
                        except Exception:
                            _base.rt._LOG.exception("entity update failed for %s", did)
                elif is_prop:
                    for ent in ecbs:
                        if type(ent)._on_push is _base.rt._BASE_ENTITY_ON_PUSH and payload not in ent._refs:
                            continue
                        try:
                            ent._on_push(kind, payload)
                        except Exception:
                            _base.rt._LOG.exception("entity update failed for %s", did)
                else:
                    for ent in ecbs:
                        try:
                            ent._on_push(kind, payload)
                        except Exception:
                            _base.rt._LOG.exception("entity update failed for %s", did)
        cbs = self._listeners.get(did)
        if cbs:
            for cb in cbs:
                try:
                    cb(kind, payload)
                except Exception:
                    _base.rt._LOG.exception("entity update failed for %s", did)
        trigger_dids = getattr(self, "_trigger_dids", None)
        if (
            kind in ("event", "prop")
            and trigger_dids
            and did in trigger_dids
            and self.hass is not None
            and not getattr(self.hass, "is_stopping", False)
        ):
            with contextlib.suppress(Exception):
                _base.rt.async_dispatcher_send(self.hass, f"{DOMAIN}_push_{did}", kind, payload)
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
