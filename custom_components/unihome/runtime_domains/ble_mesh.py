"""BLE/Mesh room assignment, discovery, router SSH BLE proxies, and reset self-healing."""
from __future__ import annotations



import contextlib
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .. import _util

from ..bridges.esphome import EspHomeHaBridge
from ..core import proximity_room as _proximity_room, stack_adapter as sa
from . import _base


class BleMeshOpsMixin:
    async def async_apply_switch_flex_mode(
        self, dids: Iterable[str] | None = None, *, force: bool = False
    ) -> dict[str, int]:
        """Enable flex-switch mode on matching relay/wall switches when enabled in options.

        Never performs a blind write: when the cached value is missing, reads the live property
        first and skips writing if the read fails or the property is already at the target value.
        Deduplicates concurrent runs per ``did`` via ``_flex_inflight``.
        """
        stats = {"matched": 0, "updated": 0, "skipped": 0, "failed": 0}
        if getattr(self, "entry", None) is None or not self.option("auto_enable_switch_flex_mode", False) or getattr(self, "_stopped", False):
            return stats
        if self._flex_applied is None:
            self._flex_applied = set()
        if getattr(self, "_flex_inflight", None) is None:
            self._flex_inflight = set()
        inflight = self._flex_inflight
        targets = list(dids) if dids is not None else list(self.hub.devices)
        if force:
            if dids is None:
                self._flex_applied.clear()
            else:
                for d in targets:
                    self._flex_applied.discard(d)
        sem = _base.rt.asyncio.Semaphore(2)

        def _is_flex_target(cur: Any, target_val: Any) -> bool:
            if cur is None:
                return False
            return (isinstance(target_val, bool) and cur is target_val) or (
                not isinstance(target_val, bool)
                and not isinstance(cur, bool)
                and str(cur) == str(target_val)
            )

        async def _apply_one(did: str) -> None:
            if getattr(self, "_stopped", False) or did in self.excluded:
                return
            if not force and did in self._flex_applied:
                return
            if did in inflight:
                return
            inflight.add(did)
            try:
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
                    hit = _base.rt.find_switch_flex_prop(spec, getattr(info, "model", ""))
                    if hit is None:
                        return
                    stats["matched"] += 1
                    siid, piid, target_val = hit
                    cur = self.value(did, siid, piid)
                    if cur is None:
                        get_props = getattr(self.hub, "get_props", None)
                        if callable(get_props):
                            try:
                                res = await get_props([sa.prop_key(did, siid, piid)])
                            except Exception:
                                stats["failed"] += 1
                                _base.rt._LOG.debug("flex-mode pre-read failed for %s", did, exc_info=True)
                                return
                            for pv in res or ():
                                pkey = getattr(pv, "key", None)
                                if (
                                    pkey is not None
                                    and getattr(pkey, "did", None) == did
                                    and getattr(pkey, "siid", None) == siid
                                    and getattr(pkey, "piid", None) == piid
                                    and getattr(pv, "code", -1) == 0
                                    and getattr(pv, "value", None) is not None
                                ):
                                    cur = pv.value
                                    break
                    if cur is None:
                        stats["failed"] += 1
                        _base.rt._LOG.debug("skipping blind flex-mode write for %s (current state unknown)", did)
                        return
                    if _is_flex_target(cur, target_val):
                        self._flex_applied.add(did)
                        stats["skipped"] += 1
                        return
                    try:
                        await self.async_set(did, {(siid, piid): target_val})
                        self._flex_applied.add(did)
                        stats["updated"] += 1
                    except Exception:
                        stats["failed"] += 1
                        _base.rt._LOG.debug("auto flex switch apply failed for %s", did, exc_info=True)
            finally:
                inflight.discard(did)

        await _base.rt.asyncio.gather(*(_apply_one(did) for did in targets))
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
            else _base.rt.esphome_enabled(getattr(getattr(self, "entry", None), "options", None))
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

        dev_reg = dr.async_get(self.hass)
        area_reg = ar.async_get(self.hass)
        all_nids = list(esp.node_ids())
        if node_ids is None:
            self._last_esphome_room_assign_ts = _base.rt.time.monotonic()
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
            res = _proximity_room.resolve_esphome_proxy_room(self, nid, dev_reg=dev_reg, area_reg=area_reg)
            if res is None:
                continue
            room_name, _home_name, why = res
            area = area_reg.async_get_or_create(room_name)
            dev_reg.async_update_device(dev.id, area_id=area.id)
            assigned += 1
            _base.rt._LOG.info("Auto-assigned ESPHome node %s (%s) to room %s (%s)", nid, did, room_name, why)
        if assigned and not getattr(self, "_stopped", False) and getattr(self, "_panel_subs", None):
            with contextlib.suppress(Exception):
                self.panel_push("devices", self.devices_payload())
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
        now = _base.rt.time.monotonic()
        cached = getattr(self, "_cloud_room_cache", None)
        if cached is not None and cached[0] == cache_key and (now - cached[1]) < 60.0:
            return cached[2]

        inflight = getattr(self, "_cloud_room_inflight", None)
        if not isinstance(inflight, dict):
            inflight = {}
            self._cloud_room_inflight = inflight
        fut = inflight.get(cache_key)
        if fut is not None:
            return await _base.rt.asyncio.shield(fut)

        loop = _base.rt.asyncio.get_running_loop()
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
            self._cloud_room_cache = (cache_key, _base.rt.time.monotonic(), room_map)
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
            and _proximity_room.is_ble_or_mesh_device(info)
            and not _base.rt.room_of(info)
            and d not in known_acct_dids
            for d in targets
        )
        if acct is not None:
            if needs_check:
                cloud_room_by_did = await _base.rt.UniHomeRuntime._async_get_cloud_room_map(self, acct)
            else:
                acct_data = getattr(acct, "data", None)
                cache_key = (
                    str(acct_data.get("user_id") or "") if isinstance(acct_data, Mapping) else "",
                    str(acct_data.get("region") or "") if isinstance(acct_data, Mapping) else "",
                )
                cached = getattr(self, "_cloud_room_cache", None)
                if cached is not None and cached[0] == cache_key and (_base.rt.time.monotonic() - cached[1]) < 60.0:
                    cloud_room_by_did = cached[2]

        assigned = 0
        recorded_rooms: list[tuple[str, str, str]] = []
        for did in targets:
            if getattr(self, "_stopped", False) or did in self.excluded:
                continue
            info = self.hub.device(did)
            if not _proximity_room.is_ble_or_mesh_device(info) or _base.rt.room_of(info):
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
                res = _proximity_room.resolve_nearest_ble_mesh_room(self, info)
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
            _base.rt._LOG.info("Auto-assigned BLE/Mesh device %s to room %s (%s)", did, room_name, why)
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
        auto_discover = bool(self.option("ble_auto_discover_join", True))
        ble = getattr(getattr(self, "stack", None), "ble", None)
        allow_discovery = auto_discover
        if ble is not None:
            raw_opts = getattr(getattr(self, "entry", None), "options", {}) or {}
            ble_settings = getattr(ble, "settings", None)
            if ble_settings is not None and "ble_accept_unknown_plain" not in raw_opts:
                raw_ble = raw_opts.get("ble")
                if not isinstance(raw_ble, Mapping) or "accept_unknown_plain" not in raw_ble:
                    ble_settings.accept_unknown_plain = auto_discover
            ble.on_unknown_device = self._on_unknown_ble_device
            ble.on_provisioned_device = getattr(self, "_on_provisioned_ble_device", None)
            if ble_settings is not None:
                allow_discovery = bool(auto_discover or getattr(ble_settings, "accept_unknown_plain", False))
        with contextlib.suppress(Exception):
            from unihome.net.io_hub import set_allow_discovery_ads

            set_allow_discovery_ads(allow_discovery)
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
            lock = self._router_ble_lock = _base.rt.asyncio.Lock()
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
            from ..core.mesh_self_heal import MeshResetSelfHealer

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
            return any(tok in ml for tok in _base.rt._MESH_GATEWAY_MODEL_TOKENS)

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
            loop = _base.rt.asyncio.get_running_loop()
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
                        now_m = _base.rt.time.monotonic()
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
    def stop_ble_mesh_self_heal_watchdog(self, *, include_pending: bool = True) -> None:
        """Cancel BLE Mesh reset self-heal watchdog (and pending triggers when unloading)."""
        attrs: tuple[str, ...] = (
            ("_self_heal_watchdog", "_self_heal_trigger_handle", "_esphome_room_warmup_handle")
            if include_pending
            else ("_self_heal_watchdog",)
        )
        for attr in attrs:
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
            loop = _base.rt.asyncio.get_running_loop()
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
    def _on_provisioned_ble_device(self, mac: str) -> None:
        if getattr(self, "_stopped", False):
            return
        healer = getattr(self, "_mesh_self_healer", None)
        if healer is not None and getattr(healer, "_pending_reset_macs", None):
            healer.note_live_device_activity(mac=mac, source="ble")
    def _on_unknown_ble_device(self, rec: Mapping[str, Any]) -> None:
        if getattr(self, "_stopped", False) or getattr(self, "entry", None) is None:
            return
        rec_mac = _util.norm_mac_colon(rec.get("mac") or "")
        owned_fn = getattr(self, "_esphome_owned_macs", None)
        if rec_mac and callable(owned_fn) and rec_mac in owned_fn():
            return
        acct = getattr(self, "account", None)
        if rec.get("unprovisioned"):
            if self.option("ble_mesh_reset_self_heal", True) and acct is not None and getattr(acct, "api", None) is not None:
                norm_mac = _util.norm_mac_colon(rec.get("mac") or "")
                if norm_mac:
                    healer = self.mesh_self_healer
                    if healer.is_known_mac(norm_mac) and not healer._has_fresh_registered_evidence(norm_mac):
                        if healer.note_reset_detected(norm_mac) is not None:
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
        now = _base.rt.time.monotonic()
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
            loop = _base.rt.asyncio.get_running_loop()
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
        owned_fn = getattr(self, "_esphome_owned_macs", None)
        esp_macs = owned_fn() if callable(owned_fn) else frozenset()
        known_by_mac = {
            norm: info
            for info in self.hub.devices.values()
            if (norm := _util.norm_mac_colon(getattr(info, "mac", "") or ""))
        }
        from unihome.transports.gateway_root.converters import catalog as xg3_catalog
        from ..core.proximity_room import predict_nearest_room_for_mac

        xg3_ready = xg3_catalog.is_loaded()
        rble = getattr(self, "router_ble", None)
        rble_ids = rble.proxy_ids() if rble is not None and callable(getattr(rble, "proxy_ids", None)) else set()
        rble_label_fn = getattr(rble, "label_for", None) if rble is not None else None
        out: list[dict[str, Any]] = []
        for raw in fn(max_age_s=max_age_s) or ():
            mac = _util.norm_mac_colon(raw.get("mac") or "")
            unprov = bool(raw.get("unprovisioned"))
            is_mesh = bool(raw.get("is_mesh"))
            known_info = known_by_mac.get(mac)
            if not mac or mac in esp_macs or (known_info is not None and not unprov):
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
            if not model and pdid and xg3_ready:
                hit = xg3_catalog.lookup(pdid)
                if hit is not None:
                    model = str(getattr(hit[1], "model", "") or "")
            name = (str(getattr(known_info, "name", "") or "") if known_info is not None else "") or (
                self.product_name(model) if model else ""
            )
            if name == model:
                name = ""
            pred = predict_nearest_room_for_mac(self, mac, is_mesh=is_mesh)
            known_room = (_base.rt.room_of(known_info) or "") if known_info is not None else ""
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
            lock = _base.rt.asyncio.Lock()
            self._ble_join_lock = lock
        async with lock:
            now = _base.rt.time.monotonic()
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
                synced_rooms = 0
                if sync_res.get("updated_rooms"):
                    with contextlib.suppress(Exception):
                        synced_rooms = await self.async_sync_cloud_rooms(sync_res["updated_rooms"])
                removed_count = 0
                if sync_res.get("removed_dids"):
                    with contextlib.suppress(Exception):
                        removed_count = await self.async_sync_cloud_removed_devices(sync_res["removed_dids"])
                if isinstance(sync_res, Mapping) and sync_res.get("ok"):
                    with contextlib.suppress(Exception):
                        removed_count += await self.async_reconcile_cloud_deleted_devices()
                applied = False
                with contextlib.suppress(Exception):
                    apply_fn = getattr(self, "_async_apply_account", None)
                    applied = await (
                        apply_fn(acct) if callable(apply_fn) else _base.rt.UniHomeRuntime._async_apply_account(self, acct)
                    )
                if not applied and getattr(getattr(self, "stack", None), "apply_account", None) is None:
                    self.invalidate_ble_cache()
            else:
                synced_rooms = 0
                removed_count = 0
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
            reconcile_esp_fn = getattr(self, "async_reconcile_esphome_shadow_devices", None)
            if callable(reconcile_esp_fn):
                with contextlib.suppress(Exception):
                    removed_count += await reconcile_esp_fn()
            is_shadow_fn = getattr(self, "_is_esphome_shadow_device", None)
            joined_dids = sorted(
                d
                for d in cand_dids
                if (d_info := self.hub.device(d)) is not None
                and d not in self.excluded
                and not (callable(is_shadow_fn) and is_shadow_fn(d, d_info))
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
            if (joined_dids or synced_rooms or removed_count) and not getattr(self, "_stopped", False) and getattr(self, "_panel_subs", None):
                with contextlib.suppress(Exception):
                    self.panel_push("devices", self.devices_payload())
            return {
                "ok": True,
                "cloud_synced": bool(sync_res.get("ok")),
                "joined_dids": joined_dids,
                "joined_count": len(joined_dids),
                "removed_devices": removed_count,
                "updated_keys": int(sync_res.get("updated_keys") or 0),
                "assigned_rooms": assigned,
                "synced_rooms": synced_rooms,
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
            loop = _base.rt.asyncio.get_running_loop()
        except RuntimeError:
            self._spawn(self.async_assign_ble_mesh_room(dids))
            return
        if dids is None:
            if "*" not in handles:
                def _fire_all() -> None:
                    handles.pop("*", None)
                    if not getattr(self, "_stopped", False):
                        self._spawn(self.async_assign_ble_mesh_room(None))

                handles["*"] = loop.call_later(delay_s, _fire_all)
            return
        for did in dids:
            if did in handles:
                continue
            def _fire(target_did: str = did) -> None:
                handles.pop(target_did, None)
                if not getattr(self, "_stopped", False):
                    self._spawn(self.async_assign_ble_mesh_room([target_did]))

            handles[did] = loop.call_later(delay_s, _fire)
