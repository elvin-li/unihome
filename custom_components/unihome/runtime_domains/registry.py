"""HA device/area/entity registry synchronization, home resolution, and prop read/write."""
from __future__ import annotations



import contextlib
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

from .. import _util
from ..const import DOMAIN, PUSH_COALESCE_S
from ..core import stack_adapter as sa
from . import _base


class DeviceRegistryMixin:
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
                    if isinstance(idx, dict):
                        self._reg_idx_fp = (-1, None)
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
                    if gone:
                        self._reg_idx_fp = (-1, None)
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
            _base.rt._LOG.debug("post-enable refresh of %s failed: %s", did, type(err).__name__)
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
        mgr = getattr(self, "manager", None)
        inv_did = getattr(mgr, "invalidate_did_reg_cache", None)
        if callable(inv_did):
            inv_did(did)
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
        self._invalidate_vrf_group_cache()
        self._did_to_dev_id = None
        self._ext_reg_gen = int(getattr(self, "_ext_reg_gen", 0)) + 1
        self._ext_reg_idx = None
        self._ext_reg_idx_fp = None
        mgr = getattr(self, "manager", None)
        inv = getattr(mgr, "invalidate_reg_cache", None)
        if callable(inv):
            inv()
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
            return _base.rt.get_device_by_did(dev_reg, did, getattr(self.entry, "entry_id", None))
        devices_map = getattr(dev_reg, "devices", None)
        if (
            not isinstance(devices_map, Mapping)
            or "async_get_device" in getattr(dev_reg, "__dict__", {})
        ):
            return _base.rt.get_device_by_did(dev_reg, did, getattr(self.entry, "entry_id", None))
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
        room = _base.rt.room_of(info)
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
                    _add(str(_base.rt.room_of(dev) or ""), hname)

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
    def value(self, did: str, siid: int, piid: int) -> Any:
        hub = self.hub
        cv = getattr(hub, "cached_value", None)
        if cv is not None and "cached" not in getattr(hub, "__dict__", {}):
            return cv(did, siid, piid)
        pv = hub.cached(sa.prop_key(did, siid, piid))
        return None if pv is None else pv.value
    def available(self, did: str) -> bool:
        healer = getattr(self, "_mesh_self_healer", None)
        if healer is not None and healer.is_pending_reset_did(did):
            return False
        info = self.hub.device(did)
        if info is None:
            return False
        # Proxy devices (proxy.*) do not keep persistent cloud/hub sessions;
        # real online status is respected for all other devices including blt.*.
        if info.online is not False or did.startswith("proxy."):
            return True
        video = getattr(self, "video", None)
        if video is not None:
            from unihome.core.device_classify import is_camera_model

            if is_camera_model(str(getattr(info, "model", "") or "")):
                lan_fn = getattr(video, "is_camera_lan_online", None)
                if callable(lan_fn) and lan_fn(
                    did=did,
                    mac=str(getattr(info, "mac", "") or ""),
                    host=str(getattr(info, "ip", "") or ""),
                ):
                    return True
        return False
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
        ok_keys = tuple(
            (r.key.siid, r.key.piid)
            for r in res
            if is_write_ok(getattr(r, "code", 0)) and getattr(r, "key", None) is not None
        )
        if not ok_keys and res and not bad:
            ok_keys = tuple(values)
        if ok_keys:
            self._notify_props_batch(did, ok_keys)
        if not bad and res:
            healer = getattr(self, "_mesh_self_healer", None)
            if healer is not None and getattr(healer, "_pending_reset_macs", None):
                healer.note_live_device_activity(did=did, source="user_write")
            reads = getattr(getattr(self, "supervisor", None), "reads", None)
            note = getattr(reads, "note_push", None)
            if callable(note):
                note(did)
            self.schedule_vrf_write_confirm(did, values)
            poke_lan = getattr(self, "poke_fast_lan_poll", None)
            if callable(poke_lan):
                poke_lan(did)
        if bad or not res:
            code = bad[0].code if bad else -1
            raise HomeAssistantError(f"UniHome: device {did} rejected the write (code {code})")
    def _cached_integration_version(self) -> str:
        """Return cached manifest version without synchronous file I/O on the event loop."""
        ver = _base.rt._INTEGRATION_VERSION
        if ver is not None:
            self._cached_version = ver
            return ver
        cached = getattr(self, "_cached_version", None)
        if cached is not None:
            return cached
        if _base.rt._STALE_INTEGRATION_VERSION is not None:
            return _base.rt._STALE_INTEGRATION_VERSION
        hass = getattr(self, "hass", None)
        if not getattr(self, "_stopped", False) and callable(getattr(hass, "async_add_executor_job", None)):
            try:
                _base.rt.asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                self._spawn(_util.run_blocking(hass, _base.rt.integration_version), name="unihome_warm_version")
        return "0"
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
        mfg = str(raw_mfg).strip() if raw_mfg and str(raw_mfg).strip() else _base.rt.manufacturer(info.model)
        pname = self.product_name(info.model)
        dev_model = f"{pname} ({info.model})" if pname and info.model and pname != info.model else (info.model or None)
        eff_name = info.name or info.model or info.did
        return eff_name, dev_model, mfg, _base.rt.sw_version(info), _base.rt.room_of(info), getattr(info, "parent_did", None)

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
            "configuration_url": _base.rt._CONFIGURATION_URL,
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
                    from ..core.proximity_room import resolve_nearest_ble_mesh_room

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
                                _base.rt.asyncio.get_running_loop()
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
