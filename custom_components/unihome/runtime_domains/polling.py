"""Cloud auth callbacks, scene sync, adaptive polling, and pilot VRF read/confirm."""
from __future__ import annotations



import contextlib
import inspect
import math
import sys
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from homeassistant.core import callback

from .. import _util

from ..core import stack_adapter as sa
from ..core import vrf_poll as _vrf_poll
from ..core.supervisor import ISSUE_LOGIN
from . import _base


_FAST_LAN_MAX_KEYS = 8
_FAST_LAN_SKIP_SERVICES = frozenset({"device-information", "indicator-light"})
_FAST_LAN_CORE_PROP_NAMES = frozenset(
    {
        "on",
        "brightness",
        "color-temperature",
        "color",
        "mode",
        "working-time",
        "status",
        "fault",
        "fan-level",
        "target-temperature",
        "temperature",
        "relative-humidity",
        "electric-power",
        "power-consumption",
        "electric-current",
        "voltage",
        "curtain-status",
        "current-position",
        "target-position",
        "motor-control",
    }
)


def _transport_push_verified(t: Any, tdid: str) -> bool:
    check = getattr(t, "has_verified_push", None)
    if callable(check):
        return bool(check(tdid))
    return bool(t.has_push(tdid))


class PollingVrfMixin:
    def _invalidate_vrf_group_cache(self, did: str | None = None) -> None:
        cache = getattr(self, "_vrf_group_cache", None)
        if not isinstance(cache, dict):
            return
        if did is None:
            cache.clear()
        else:
            cache.pop(did, None)
    def _resolve_vrf_groups_cached(
        self,
        did: str,
        model: str,
        spec: Any,
        poll_interval: int,
        active_keys_fn: Any = None,
    ) -> tuple[tuple[tuple[int, int], ...], float, tuple[tuple[int, int], ...], float]:
        if spec is None or "_active_refresh_keys" in getattr(self, "__dict__", {}):
            return _vrf_poll.resolve_groups(did, model, spec, poll_interval, active_keys_fn)
        mgr = getattr(self, "manager", None)
        descs = (getattr(mgr, "descs", None) or {}).get(did)
        if descs and any(self._is_diagnostic_text_desc(d) for d in descs if getattr(d, "props", None)):
            return _vrf_poll.resolve_groups(did, model, spec, poll_interval, active_keys_fn)
        from unihome.core.customizes.store import get_user_customizes

        ckey = (
            id(spec),
            model,
            int(poll_interval),
            id(descs),
            int(getattr(self, "_ext_reg_gen", 0)),
            id(get_user_customizes()),
            id(_vrf_poll.resolve_groups),
        )
        cache = getattr(self, "_vrf_group_cache", None)
        if not isinstance(cache, dict):
            cache = self._vrf_group_cache = {}
        hit = cache.get(did)
        if hit is not None and hit[0] == ckey:
            return hit[1]
        res = _vrf_poll.resolve_groups(did, model, spec, poll_interval, active_keys_fn)
        if len(cache) >= 256 and did not in cache:
            cache.pop(next(iter(cache)), None)
        cache[did] = (ckey, res)
        return res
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
                _base.rt._LOG.exception("could not start the reauth flow")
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
            _base.rt._LOG.warning("rescan after cloud login failed: %s", type(e).__name__)
        if getattr(self, "_stopped", False):
            return 0
        sup = getattr(self, "supervisor", None)
        if sup is not None:
            sup.look_soon()          # subscribe to the health of paths the rescan added
        n = 0
        for _name, t in self._router_transports():
            if getattr(self, "_stopped", False):
                return n
            if sa.kind_str(t.kind) not in ("cloud_http", "cloud_mqtt"):
                continue
            lister = getattr(t, "list_devices", None)
            if sa.kind_str(t.kind) == "cloud_http" and callable(lister):
                try:
                    await lister()
                except Exception as e:
                    _base.rt._LOG.debug("cloud device list after login failed: %s", type(e).__name__)
                if getattr(self, "_stopped", False):
                    return n
            if sup is not None:
                sup.on_path_back(t)
            n += 1
        if getattr(self, "_stopped", False):
            return n
        await self.async_sync_scenes()
        if getattr(self, "_stopped", False):
            return n
        consume_removed = getattr(self.account, "consume_removed_dids", None)
        if callable(consume_removed):
            pending_removed = consume_removed()
            if pending_removed:
                with contextlib.suppress(Exception):
                    await self.async_sync_cloud_removed_devices(pending_removed)
        with contextlib.suppress(Exception):
            await self.async_reconcile_cloud_deleted_devices()
        self.reconfigure_cloud_room_sync()
        return n
    def register_scenes(self, add: Callable[[list[Any]], None]) -> None:
        self._scene_adder = add
    async def async_sync_scenes(self) -> int:
        """Create or update HA scene entities from the account snapshot; remove vanished ones."""
        if self._scene_adder is None or self.account is None:
            return 0
        lock = getattr(self, "_scene_sync_lock", None)
        if lock is None:
            lock = self._scene_sync_lock = _base.rt.asyncio.Lock()
        async with lock:
            scenes_fn = getattr(self.account, "scenes", None)
            rows = list(scenes_fn()) if callable(scenes_fn) else []
            from ..scene import UniHomeScene

            wanted = {str(r["id"]): r for r in rows if r.get("id") and r.get("name")}
            removed = [sid for sid in list(self._scene_entities) if sid not in wanted]
            for sid in removed:
                ent = self._scene_entities.pop(sid)
                rm = getattr(ent, "async_remove", None)
                if callable(rm):
                    try:
                        await rm(force_remove=True)
                    except Exception:
                        _base.rt._LOG.debug("scene removal failed for %s", sid)
            if getattr(self, "_stopped", False) or self._scene_adder is None:
                return len(self._scene_entities)
            to_add: list[Any] = []
            for sid, row in wanted.items():
                if sid in self._scene_entities:
                    ent = self._scene_entities[sid]
                    new_name = str(row["name"])
                    new_home = str(row.get("home_id") or "")
                    changed = (
                        getattr(ent, "_attr_name", None) != new_name
                        or getattr(ent, "home_id", None) != new_home
                    )
                    ent._attr_name = new_name
                    ent.home_id = new_home
                    if changed and getattr(ent, "hass", None) is not None:
                        write_state = getattr(ent, "async_write_ha_state", None)
                        if callable(write_state):
                            write_state()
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
        cur_task = getattr(self, "_poll_task", None)
        if interval > 0 and (cur_task is None or cur_task.done()) and not getattr(self, "_stopped", False):
            bg = getattr(self.hass, "async_create_background_task", None)
            if callable(bg):
                task = bg(self._poll_loop(interval), name="unihome_poll")
            else:
                loop = getattr(self.hass, "loop", None)
                if loop is not None:
                    task = loop.create_task(self._poll_loop(interval))
                else:
                    task = _base.rt.asyncio.create_task(self._poll_loop(interval))
            self._poll_task = task

            def _clear_poll_task(done_task: _base.rt.asyncio.Task[Any]) -> None:
                if getattr(self, "_poll_task", None) is done_task:
                    self._poll_task = None

            task.add_done_callback(_clear_poll_task)
    def _restart_polling(self) -> None:
        task, self._poll_task = self._poll_task, None
        if task is not None:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()
        if not getattr(self, "_stopped", False):
            self.start_polling()
    async def _poll_loop(self, interval: int) -> None:
        def _advance(cur: float, t0: float, slept: float = 0.0) -> float:
            dt = max(0.0, _base.rt.time.monotonic() - t0)
            return cur + (max(slept, dt) if slept > 0.0 else dt)

        while not getattr(self, "_stopped", False):
            try:
                loop_now = _base.rt.time.monotonic()
                full_due = loop_now + interval * _base.rt.random.uniform(0.9, 1.1)
                has_occ = (
                    interval > _base.rt.FAST_OCCUPANCY_POLL_S and self._has_fast_occupancy_targets()
                )
                has_vrf = self._has_fast_vrf_targets()
                has_lan = (
                    interval > _base.rt.FAST_LAN_POLL_ACTIVE_S and self._has_fast_lan_targets()
                )
                if not has_occ and not has_vrf and not has_lan:
                    await _base.rt.asyncio.sleep(max(0.0, full_due - loop_now))
                else:
                    occ_due: float | None = (
                        loop_now + _base.rt.FAST_OCCUPANCY_POLL_S * _base.rt.random.uniform(0.9, 1.1)
                        if has_occ
                        else None
                    )
                    while loop_now < full_due and not getattr(self, "_stopped", False):
                        has_occ = (
                            interval > _base.rt.FAST_OCCUPANCY_POLL_S
                            and self._has_fast_occupancy_targets()
                        )
                        has_vrf = self._has_fast_vrf_targets()
                        has_lan = (
                            interval > _base.rt.FAST_LAN_POLL_ACTIVE_S
                            and self._has_fast_lan_targets()
                        )
                        if not has_occ and not has_vrf and not has_lan:
                            await _base.rt.asyncio.sleep(max(0.0, full_due - loop_now))
                            break
                        if not has_occ:
                            occ_due = None
                        elif occ_due is None:
                            occ_due = loop_now + _base.rt.FAST_OCCUPANCY_POLL_S * _base.rt.random.uniform(0.9, 1.1)
                        vrf_due = (
                            loop_now + max(0.0, float(self._next_fast_vrf_delay()))
                            if has_vrf
                            else None
                        )
                        lan_due = (
                            loop_now + max(0.0, float(self._next_fast_lan_delay()))
                            if has_lan
                            else None
                        )
                        next_due = min(d for d in (full_due, occ_due, vrf_due, lan_due) if d is not None)
                        step = max(0.0, next_due - loop_now)
                        t0 = _base.rt.time.monotonic()
                        await _base.rt.asyncio.sleep(step)
                        loop_now = _advance(loop_now, t0, step)
                        if getattr(self, "_stopped", False):
                            break
                        if (full_due - loop_now) <= 1.0:
                            rem = full_due - loop_now
                            if rem > 0.0:
                                await _base.rt.asyncio.sleep(rem)
                            break
                        occ_ready = (
                            has_occ
                            and occ_due is not None
                            and loop_now >= occ_due - 1e-6
                        )
                        vrf_ready = (
                            has_vrf
                            and vrf_due is not None
                            and loop_now >= vrf_due - 1e-6
                        )
                        lan_ready = (
                            has_lan
                            and lan_due is not None
                            and loop_now >= lan_due - 1e-6
                        )
                        if occ_ready:
                            t_occ = _base.rt.time.monotonic()
                            await self.async_poll_fast_occupancy_once()
                            loop_now = _advance(loop_now, t_occ)
                            occ_due = loop_now + _base.rt.FAST_OCCUPANCY_POLL_S * _base.rt.random.uniform(0.9, 1.1)
                        if (
                            vrf_ready
                            and not getattr(self, "_stopped", False)
                            and (full_due - loop_now) > 1.0
                        ):
                            t_vrf = _base.rt.time.monotonic()
                            await self.async_poll_fast_vrf_once()
                            loop_now = _advance(loop_now, t_vrf)
                        if (
                            lan_ready
                            and not getattr(self, "_stopped", False)
                            and (full_due - loop_now) > 1.0
                        ):
                            t_lan = _base.rt.time.monotonic()
                            await self.async_poll_fast_lan_once()
                            loop_now = _advance(loop_now, t_lan)
                if getattr(self, "_stopped", False):
                    break
                await self.async_poll_once()
            except _base.rt.asyncio.CancelledError:
                raise
            except Exception:
                _base.rt._LOG.exception("poll loop iteration failed")
                if not getattr(self, "_stopped", False):
                    await _base.rt.asyncio.sleep(min(float(interval), 5.0))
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
            if kind in _base.rt.LOCAL_KINDS:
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
        now = _base.rt.time.monotonic()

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
            if ("cloud_http" in tsrcs or "cloud_mqtt" in tsrcs) and (
                tpin is None
                or sa.kind_str(tpin).split("#", 1)[0] in ("cloud_http", "cloud_mqtt")
                or sa.kind_str(tpin).split("#", 1)[0] in _base.rt.LOCAL_KINDS
            ):
                for t in push_only_per_device:
                    if not self._passive_cloud_push_active(t, tdid, router, _push_active):
                        continue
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
            if not raw_srcs or did in excluded or info is None:
                continue
            proto = str(getattr(info, "protocol", "") or "").strip().lower()
            model_low = str(getattr(info, "model", "") or "").strip().lower()
            spec = spec_for(did) if callable(spec_for) else None
            from unihome.core.device_classify import is_mains_mesh_device, spec_has_battery

            if did.startswith("blt.") and not is_mains_mesh_device(info, spec):
                continue
            if _base.rt._is_sleepy_or_passive_device(hub, did, info):
                continue
            if proto in ("ble", "bt"):
                continue
            svc_names: set[str] = set()
            if spec is not None:
                if spec_has_battery(spec):
                    continue
                services = getattr(spec, "services", None)
                if isinstance(services, Mapping):
                    svc_names = {
                        str(getattr(s, "name", "") or "").lower()
                        for s in services.values()
                    }
            is_mains_occ = model_low in _base.rt._MAINS_OCCUPANCY_MODELS or (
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
                            str(getattr(getattr(p, "urn", None), "name", "") or "").lower() in _base.rt._OCCUPANCY_PROP_NAMES
                            or str(getattr(p, "name", "") or "").lower() in _base.rt._OCCUPANCY_PROP_NAMES
                        )
                    }
                )
                occ_keys = [PropKey(did, s, p) for s, p in pairs]
            if not occ_keys and model_low in _base.rt._MAINS_OCCUPANCY_MODELS:
                fs, fp = _base.rt._MAINS_OCCUPANCY_FALLBACK_KEY.get(model_low, (2, 1))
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
            fast_bo[did] = (fails, _base.rt.time.monotonic() + delay)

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
                _base.rt._LOG.debug("fast occupancy notify for %s failed", did)
            return True

        all_keys = list(dict.fromkeys(k for _did, keys in plan for k in keys))
        if not all_keys:
            return 0
        get_props = getattr(self.hub, "get_props", None)
        if callable(get_props):
            try:
                res = await get_props(all_keys)
            except Exception as e:
                _base.rt._LOG.debug("fast occupancy poll failed: %s", type(e).__name__)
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
    def _vrf_tracker(self) -> _vrf_poll.VrfPilotTracker:
        tracker = getattr(self, "_vrf_pilot", None)
        if tracker is None:
            tracker = self._vrf_pilot = _vrf_poll.VrfPilotTracker()
        return tracker
    def vrf_pilot_diagnostics(self) -> dict[str, Any] | None:
        tracker = getattr(self, "_vrf_pilot", None)
        if tracker is None:
            return None
        return tracker.snapshot(_base.rt.time.monotonic())
    def _vrf_local_transport(
        self, did: str, local_transports: list[Any], router: Any
    ) -> tuple[Any | None, str | None]:
        if int(getattr(self, "_poll_interval", 0) or 0) <= 0:
            return (None, "poll_disabled")
        if did in (getattr(self, "excluded", ()) or ()):
            return (None, "excluded")
        rt_pins = getattr(self, "pins", None)
        r_pins = getattr(router, "_pins", None) if router is not None else None
        pin_name = (
            (r_pins.get(did) if isinstance(r_pins, Mapping) else None)
            or (rt_pins.get(did) if isinstance(rt_pins, Mapping) else None)
        )
        pin_base: str | None = None
        if pin_name:
            pin_base = sa.kind_str(pin_name).split("#", 1)[0]
            if pin_base not in _base.rt.LOCAL_KINDS:
                return (None, "pinned_non_local")
        stats_name = getattr(router, "stats_name", None) if router is not None else None
        t_breakers = getattr(router, "_transport_breakers", None) if router is not None else None
        d_breakers = getattr(router, "_breakers", None) if router is not None else None
        first_reason: str | None = None
        for t in local_transports:
            tkind = sa.kind_str(getattr(t, "kind", ""))
            tname = None
            if callable(stats_name):
                with contextlib.suppress(Exception):
                    tname = stats_name(t)
            if pin_name:
                if "#" in str(pin_name):
                    if tname != pin_name:
                        continue
                elif tkind != pin_base:
                    continue
            h = getattr(t, "health", None)
            if h is not None and getattr(h, "connected", True) is False:
                first_reason = first_reason or "local_disconnected"
                continue
            is_sb = getattr(t, "is_standby_for", None)
            if callable(is_sb):
                with contextlib.suppress(Exception):
                    if is_sb(did):
                        first_reason = first_reason or "local_standby"
                        continue
            push_only = getattr(t, "is_push_only_read", None)
            if callable(push_only):
                with contextlib.suppress(Exception):
                    if push_only(did):
                        first_reason = first_reason or "local_push_only"
                        continue
            if tname and isinstance(t_breakers, Mapping):
                tbr = t_breakers.get(tname)
                if tbr is not None and str(getattr(getattr(tbr, "state", None), "name", "") or "") == "OPEN":
                    first_reason = first_reason or "breaker_open"
                    continue
            if tname and isinstance(d_breakers, Mapping):
                dbr = d_breakers.get((tname, did))
                if dbr is not None and str(getattr(getattr(dbr, "state", None), "name", "") or "") == "OPEN":
                    first_reason = first_reason or "breaker_open"
                    continue
            can_reach = getattr(t, "can_reach", None)
            if callable(can_reach):
                try:
                    if not can_reach(did):
                        first_reason = first_reason or "local_unreachable"
                        continue
                except Exception:
                    first_reason = first_reason or "local_unreachable"
                    continue
            return (t, None)
        return (None, first_reason or "no_local")
    def _vrf_collect_targets(
        self,
        local_transports: list[Any],
        router: Any,
        *,
        only_dids: set[str] | None = None,
        poll_only_if_no_local: bool | None = None,
        stamp_heavy: bool = True,
    ) -> list[
        tuple[
            str,
            Any,
            Any,
            tuple[tuple[int, int], ...],
            float,
            tuple[tuple[int, int], ...],
            float,
        ]
    ]:
        if getattr(self, "_stopped", False):
            return []
        poll_interval = int(getattr(self, "_poll_interval", 0) or 0)
        if poll_interval <= 0:
            return []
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
        spec_for = getattr(hub, "spec_for", None)
        if not callable(get_sources) or not callable(spec_for):
            return []
        if poll_only_if_no_local is None:
            poll_only_if_no_local = bool(self._poll_transport_context()[-1])
        excluded = getattr(self, "excluded", ()) or ()
        active_keys_fn = getattr(self, "_active_refresh_keys", None)
        if (
            not stamp_heavy
            and active_keys_fn is not None
            and getattr(active_keys_fn, "__func__", None) is _base.rt.UniHomeRuntime._active_refresh_keys
        ):
            raw_active_keys_fn = active_keys_fn

            def _peek_active_keys(d: str, ks: list[Any]) -> list[Any]:
                return raw_active_keys_fn(d, ks, stamp_heavy=False)

            active_keys_fn = _peek_active_keys
        tracker = self._vrf_tracker()
        targets: list[
            tuple[
                str,
                Any,
                Any,
                tuple[tuple[int, int], ...],
                float,
                tuple[tuple[int, int], ...],
                float,
            ]
        ] = []
        groups_by_parent: dict[str, list[str]] = {}
        core_iv = _vrf_poll.FAST_VRF_CORE_INTERVAL_S
        for did, info in list(devices_map.items()):
            if only_dids is not None and did not in only_dids:
                continue
            if did in excluded or not _vrf_poll.is_pilot_vrf(did, info):
                continue
            if not get_sources(did):
                continue
            spec = spec_for(did)
            if spec is None:
                continue
            local_tr, skip_reason = self._vrf_local_transport(did, local_transports, router)
            if local_tr is None:
                tracker.note_skip(skip_reason or "no_local")
                continue
            if poll_only_if_no_local:
                tracker.note_skip("poll_only_if_no_local")
                continue
            model = str(getattr(info, "model", "") or "")
            core_pairs, core_interval, slow_pairs, slow_interval = self._resolve_vrf_groups_cached(
                did, model, spec, poll_interval, active_keys_fn
            )
            if not core_pairs and not slow_pairs:
                continue
            core_iv = core_interval
            parent_did = _vrf_poll.parent_did_of(did, info)
            groups_by_parent.setdefault(parent_did, []).append(did)
            targets.append(
                (did, info, local_tr, core_pairs, core_interval, slow_pairs, slow_interval)
            )
        if targets:
            tracker.ensure_stagger(groups_by_parent, core_iv, _base.rt.time.monotonic())
        return targets
    def _has_fast_vrf_targets(self) -> bool:
        if getattr(self, "_stopped", False) or int(getattr(self, "_poll_interval", 0) or 0) <= 0:
            return False
        hub = getattr(self, "hub", None)
        stack = getattr(self, "stack", None)
        if hub is None or stack is None:
            return False
        devices_map = getattr(hub, "devices", None)
        if not isinstance(devices_map, Mapping) or not devices_map:
            return False
        excluded = getattr(self, "excluded", ()) or ()
        if not any(
            did not in excluded and _vrf_poll.is_pilot_vrf(did, info)
            for did, info in list(devices_map.items())
        ):
            return False
        _, _, _, local_transports, router, *_, poll_only_if_no_local = self._poll_transport_context()
        if poll_only_if_no_local:
            return False
        return bool(
            self._vrf_collect_targets(
                local_transports, router, poll_only_if_no_local=False, stamp_heavy=False
            )
        )
    def _next_fast_vrf_delay(self) -> float:
        tracker = getattr(self, "_vrf_pilot", None)
        if tracker is None:
            return _vrf_poll.FAST_VRF_CORE_INTERVAL_S
        _, _, _, local_transports, router, *_, poll_only_if_no_local = self._poll_transport_context()
        if poll_only_if_no_local:
            return _vrf_poll.FAST_VRF_CORE_INTERVAL_S
        targets = self._vrf_collect_targets(
            local_transports, router, poll_only_if_no_local=False, stamp_heavy=False
        )
        if not targets:
            return _vrf_poll.FAST_VRF_CORE_INTERVAL_S
        return tracker.next_delay(
            [
                (did, core_pairs, core_interval, slow_pairs, slow_interval)
                for did, _info, _tr, core_pairs, core_interval, slow_pairs, slow_interval in targets
            ],
            _base.rt.time.monotonic(),
        )
    @staticmethod
    def _current_asyncio_task() -> Any | None:
        cur_fn = getattr(sys.modules.get("asyncio"), "current_task", None)
        if not callable(cur_fn):
            return None
        with contextlib.suppress(RuntimeError):
            return cur_fn()
        return None
    def _cancel_vrf_read_tasks(self, did: str | None = None) -> None:
        read_tasks = getattr(self, "_vrf_read_tasks", None)
        if not read_tasks:
            return
        cur = self._current_asyncio_task()
        if did is None:
            for tset in list(read_tasks.values()):
                for t in list(tset):
                    if t is not cur and not t.done():
                        t.cancel()
            read_tasks.clear()
            return
        tset = read_tasks.pop(did, None)
        if tset:
            for t in list(tset):
                if t is not cur and not t.done():
                    t.cancel()
    def _drop_vrf_device(self, did: str) -> None:
        self._invalidate_vrf_group_cache(did)
        self._cancel_vrf_confirm_timers(did)
        self._cancel_vrf_read_tasks(did)
        inflight = getattr(self, "_vrf_inflight", None)
        if inflight is not None:
            inflight.discard(did)
        tracker = getattr(self, "_vrf_pilot", None)
        if tracker is not None:
            tracker.forget(did)
    async def _vrf_read_local(
        self, did: str, local_tr: Any, pairs: tuple[tuple[int, int], ...]
    ) -> list[Any] | None:
        from unihome.core.types import PropKey

        if getattr(self, "_stopped", False) or did in (getattr(self, "excluded", ()) or ()):
            return []
        keys = [PropKey(did, s, p) for s, p in pairs]
        if not keys:
            return []
        hub = self.hub
        is_real_hub = callable(getattr(hub, "_store", None)) and "get_props" not in getattr(
            hub, "__dict__", {}
        )
        if is_real_hub and not callable(getattr(local_tr, "get_props", None)):
            return []
        tracker = self._vrf_tracker()
        gen = tracker.generation(did)
        use_direct = is_real_hub
        reader = local_tr.get_props if use_direct else hub.get_props
        cached_fn = getattr(hub, "cached", None)
        out: list[Any] | None = None
        changed_pairs: list[tuple[int, int]] = []
        read_tasks = getattr(self, "_vrf_read_tasks", None)
        if read_tasks is None:
            read_tasks = self._vrf_read_tasks = {}
        cur_task = self._current_asyncio_task()
        bucket = read_tasks.setdefault(did, set()) if cur_task is not None else None
        if bucket is not None and cur_task is not None:
            bucket.add(cur_task)

        def _is_stale() -> bool:
            return (
                bool(getattr(self, "_stopped", False))
                or did in (getattr(self, "excluded", ()) or ())
                or tracker.generation(did) != gen
            )

        try:
            for idx in range(0, len(keys), 10):
                if _is_stale():
                    return []
                chunk = keys[idx : idx + 10]
                real_read_t0 = sys.modules["time"].monotonic()
                res = await reader(chunk)
                if _is_stale():
                    return []
                if res is None:
                    continue
                if out is None:
                    out = []
                for pv in res:
                    out.append(pv)
                    k = getattr(pv, "key", None)
                    if use_direct:
                        prev = cached_fn(k) if (k is not None and callable(cached_fn)) else None
                        stored = hub._store(pv, kind="read", read_t0=real_read_t0)
                        if k is not None and getattr(pv, "code", -1) == 0 and stored:
                            cur = cached_fn(k) if callable(cached_fn) else pv
                            cur_val = getattr(cur, "value", getattr(pv, "value", None))
                            _missing_pv = object()
                            if (
                                prev is None
                                or getattr(prev, "code", -1) != 0
                                or getattr(prev, "value", _missing_pv) != cur_val
                            ):
                                changed_pairs.append((k.siid, k.piid))
                    elif k is not None and getattr(pv, "code", -1) == 0:
                        changed_pairs.append((k.siid, k.piid))
        finally:
            if cur_task is not None:
                cur_bucket = read_tasks.get(did)
                if cur_bucket is not None:
                    cur_bucket.discard(cur_task)
                    if not cur_bucket:
                        read_tasks.pop(did, None)
        if _is_stale():
            return []
        if changed_pairs:
            with contextlib.suppress(Exception):
                self._notify_props_batch(did, list(dict.fromkeys(changed_pairs)))
        return out
    async def _run_vrf_targets(
        self,
        targets: list[
            tuple[
                str,
                Any,
                Any,
                tuple[tuple[int, int], ...],
                float,
                tuple[tuple[int, int], ...],
                float,
            ]
        ],
    ) -> int:
        if not targets or getattr(self, "_stopped", False):
            return 0
        tracker = self._vrf_tracker()
        inflight = getattr(self, "_vrf_inflight", None)
        if inflight is None:
            inflight = self._vrf_inflight = set()
        now = _base.rt.time.monotonic()
        by_parent: dict[
            str,
            list[
                tuple[
                    str,
                    Any,
                    tuple[tuple[int, int], ...],
                    float,
                    dict[tuple[int, int], float],
                    str,
                ]
            ],
        ] = {}
        for did, info, local_tr, core_pairs, core_interval, slow_pairs, slow_interval in targets:
            if did in inflight:
                tracker.note_skip("in_flight")
                continue
            pairs, kind = tracker.plan_due(
                did, core_pairs, core_interval, slow_pairs, slow_interval, now
            )
            if not pairs or kind is None:
                continue
            from unihome.core.types import PropKey as _VrfPropKey

            self._active_refresh_keys(did, [_VrfPropKey(did, s, p) for s, p in pairs], stamp_heavy=True)
            base_intervals = {
                **{p: slow_interval for p in slow_pairs},
                **{p: core_interval for p in core_pairs},
            }
            parent = _vrf_poll.parent_did_of(did, info)
            by_parent.setdefault(parent, []).append(
                (did, local_tr, pairs, core_interval, base_intervals, kind)
            )
        if not by_parent:
            return 0

        sem = _base.rt.asyncio.Semaphore(4)

        async def _run_one(
            did: str,
            local_tr: Any,
            pairs: tuple[tuple[int, int], ...],
            core_interval: float,
            base_intervals: dict[tuple[int, int], float],
            kind: str,
        ) -> int:
            if getattr(self, "_stopped", False) or did in (getattr(self, "excluded", ()) or ()):
                return 0
            real_asyncio = sys.modules["asyncio"]
            gen = tracker.generation(did)
            inflight.add(did)
            read_task = real_asyncio.create_task(self._vrf_read_local(did, local_tr, pairs))
            try:
                tracker.record_read_attempt(kind)
                async with real_asyncio.timeout(15.0):
                    res = await read_task
            except real_asyncio.CancelledError:
                if not read_task.done():
                    read_task.cancel()
                    with contextlib.suppress(BaseException):
                        await read_task
                cur = self._current_asyncio_task()
                if not getattr(self, "_stopped", False) and (
                    cur is None or not cur.cancelling()
                ):
                    return 0
                raise
            except Exception as err:
                if not read_task.done():
                    read_task.cancel()
                    with contextlib.suppress(BaseException):
                        await read_task
                _base.rt._LOG.debug("vrf %s poll failed for %s: %s", kind, did, type(err).__name__)
                if (
                    not getattr(self, "_stopped", False)
                    and did not in (getattr(self, "excluded", ()) or ())
                    and tracker.generation(did) == gen
                ):
                    tracker.record_failure(did, core_interval, _base.rt.time.monotonic())
                return 0
            finally:
                inflight.discard(did)

            if (
                getattr(self, "_stopped", False)
                or did in (getattr(self, "excluded", ()) or ())
                or tracker.generation(did) != gen
            ):
                return 0

            now_done = _base.rt.time.monotonic()
            if res is None:
                tracker.record_read(did, pairs, now_done)
                return 1
            ok_values: dict[tuple[int, int], Any] = {}
            err_by_pair: dict[tuple[int, int], int | None] = {}
            for pv in res:
                k = getattr(pv, "key", None)
                if k is None:
                    continue
                pair = (k.siid, k.piid)
                code = getattr(pv, "code", -1)
                if code == 0:
                    ok_values[pair] = getattr(pv, "value", None)
                else:
                    err_by_pair[pair] = code if isinstance(code, int) and not isinstance(code, bool) else None
            if not ok_values:
                tracker.record_failure(did, core_interval, now_done)
                unsupported = {p: c for p, c in err_by_pair.items() if c == -4004}
                if unsupported:
                    tracker.record_prop_failures(did, unsupported, base_intervals, now_done)
                return 0
            tracker.record_read(did, ok_values.keys(), now_done)
            tracker.clear_unconfirmed_matching(did, ok_values)
            failed = {p: err_by_pair.get(p) for p in pairs if p not in ok_values}
            if failed:
                tracker.record_prop_failures(did, failed, base_intervals, now_done)
            return 1

        async def _run_parent(
            jobs: list[
                tuple[str, Any, tuple[tuple[int, int], ...], float, dict[tuple[int, int], float], str]
            ]
        ) -> int:
            ok = 0
            async with sem:
                for did, local_tr, pairs, core_interval, base_intervals, kind in jobs:
                    ok += await _run_one(did, local_tr, pairs, core_interval, base_intervals, kind)
            return ok

        counts = await _base.rt.asyncio.gather(*(_run_parent(jobs) for jobs in by_parent.values()))
        return sum(counts)
    async def async_poll_fast_vrf_once(self) -> int:
        if getattr(self, "_stopped", False):
            return 0
        _, _, _, local_transports, router, *_, poll_only_if_no_local = self._poll_transport_context()
        if poll_only_if_no_local:
            return 0
        targets = self._vrf_collect_targets(
            local_transports, router, poll_only_if_no_local=False, stamp_heavy=False
        )
        if not targets:
            return 0
        return await self._run_vrf_targets(targets)
    def _cancel_vrf_confirm_timers(self, did: str | None = None) -> None:
        handles = getattr(self, "_vrf_confirm_handles", None)
        tasks = getattr(self, "_vrf_confirm_tasks", None)
        if did is None:
            if handles:
                for h in list(handles.values()):
                    h.cancel()
                handles.clear()
            if tasks:
                cur = self._current_asyncio_task()
                for t in list(tasks.values()):
                    if t is not cur and not t.done():
                        t.cancel()
                tasks.clear()
            return
        if handles:
            h = handles.pop(did, None)
            if h is not None:
                h.cancel()
        if tasks:
            t = tasks.pop(did, None)
            cur = self._current_asyncio_task()
            if t is not None and t is not cur and not t.done():
                t.cancel()

    def schedule_vrf_write_confirm(
        self, did: str, values: Mapping[tuple[int, int], Any]
    ) -> None:
        """Schedule read-only local verification (3s then 8s) after a pilot VRF write."""
        if getattr(self, "_stopped", False) or not values:
            return
        if int(getattr(self, "_poll_interval", 0) or 0) <= 0:
            return
        if did in (getattr(self, "excluded", ()) or ()):
            return
        hub = getattr(self, "hub", None)
        dev_fn = getattr(hub, "device", None) if hub is not None else None
        info = dev_fn(did) if callable(dev_fn) else None
        if not _vrf_poll.is_pilot_vrf(did, info):
            return
        _, _, _, local_transports, router, *_ = self._poll_transport_context()
        local_tr, skip_reason = self._vrf_local_transport(did, local_transports, router)
        tracker = self._vrf_tracker()
        if local_tr is None:
            tracker.note_skip(skip_reason or "no_local")
            return
        self._cancel_vrf_confirm_timers(did)
        delays = _vrf_poll.FAST_VRF_CONFIRM_DELAYS_S
        if not delays:
            return
        spec_for = getattr(hub, "spec_for", None)
        spec = spec_for(did) if callable(spec_for) else None
        core_pairs: tuple[tuple[int, int], ...] = tuple(values)
        if spec is not None:
            resolved_core, _, _, _ = self._resolve_vrf_groups_cached(
                did,
                str(getattr(info, "model", "") or ""),
                spec,
                int(getattr(self, "_poll_interval", 60) or 60),
                getattr(self, "_active_refresh_keys", None),
            )
            if resolved_core:
                core_pairs = resolved_core
        token = tracker.begin_confirm(did, values, _base.rt.time.monotonic())
        try:
            loop = getattr(getattr(self, "hass", None), "loop", None) or _base.rt.asyncio.get_running_loop()
        except RuntimeError:
            tracker.cancel_confirm(did)
            return
        handles = getattr(self, "_vrf_confirm_handles", None)
        if handles is None:
            handles = self._vrf_confirm_handles = {}
        tasks = getattr(self, "_vrf_confirm_tasks", None)
        if tasks is None:
            tasks = self._vrf_confirm_tasks = {}

        def _schedule_step(step_idx: int, delay_s: float) -> None:
            if getattr(self, "_stopped", False):
                return
            late = loop.call_later(max(0.01, float(delay_s)), _fire_step, step_idx)
            handles[did] = late

        def _fire_step(step_idx: int) -> None:
            handles.pop(did, None)
            if getattr(self, "_stopped", False):
                return
            task = loop.create_task(_verify_step(step_idx))
            tasks[did] = task

            def _cleanup(done: _base.rt.asyncio.Task[Any]) -> None:
                if tasks.get(did) is done:
                    tasks.pop(did, None)
                if not done.cancelled():
                    exc = done.exception()
                    if exc is not None:
                        _base.rt._LOG.debug(
                            "vrf write confirm task failed for %s: %s", did, type(exc).__name__
                        )

            task.add_done_callback(_cleanup)

        async def _verify_step(step_idx: int) -> None:
            if getattr(self, "_stopped", False):
                return
            if int(getattr(self, "_poll_interval", 0) or 0) <= 0 or did in (
                getattr(self, "excluded", ()) or ()
            ):
                tracker.cancel_confirm(did)
                return
            pending_keys = tracker.confirm_keys(did, token)
            if not pending_keys:
                return
            _, _, _, cur_local, cur_router, *_ = self._poll_transport_context()
            cur_tr, cur_reason = self._vrf_local_transport(did, cur_local, cur_router)
            if cur_tr is None:
                tracker.note_skip(cur_reason or "no_local")
                tracker.finish_confirm_unconfirmed(did, token)
                return
            read_pairs = tuple(dict.fromkeys((*core_pairs, *pending_keys)))[:10]
            read_started_at = _base.rt.time.monotonic()
            gen = tracker.generation(did)
            read_versions = tracker.confirm_versions(did, token)
            from unihome.core.types import PropKey

            uw_map = getattr(self.hub, "_unconfirmed_writes", None)
            saved_uw: dict[PropKey, tuple[float, Any]] = {}
            if isinstance(uw_map, dict):
                for sp in pending_keys:
                    pk = PropKey(did, sp[0], sp[1])
                    if pk in uw_map:
                        saved_uw[pk] = uw_map[pk]
            ok_values: dict[tuple[int, int], Any] = {}
            inflight = getattr(self, "_vrf_inflight", None)
            if inflight is None:
                inflight = self._vrf_inflight = set()
            inflight.add(did)
            try:
                res = await self._vrf_read_local(did, cur_tr, read_pairs)
            except Exception as err:
                _base.rt._LOG.debug("vrf write confirm read failed for %s: %s", did, type(err).__name__)
                res = []
            finally:
                inflight.discard(did)

            if (
                getattr(self, "_stopped", False)
                or did in (getattr(self, "excluded", ()) or ())
                or tracker.generation(did) != gen
            ):
                return
            if res is not None:
                ok_values = {
                    (pv.key.siid, pv.key.piid): getattr(pv, "value", None)
                    for pv in res
                    if getattr(pv, "code", -1) == 0 and getattr(pv, "key", None) is not None
                }
                if ok_values:
                    tracker.record_read(did, ok_values.keys(), _base.rt.time.monotonic())
            active, completed = tracker.reconcile_confirm(
                did, token, ok_values, read_started_at, read_versions=read_versions
            )
            if not completed and saved_uw and isinstance(uw_map, dict):
                for pk, entry_val in saved_uw.items():
                    if (pk.siid, pk.piid) in tracker.confirm_keys(did, token) and pk not in uw_map:
                        uw_map[pk] = entry_val
            if completed or not active:
                return
            cur_delays = _vrf_poll.FAST_VRF_CONFIRM_DELAYS_S
            if step_idx + 1 < len(cur_delays):
                next_wait = float(cur_delays[step_idx + 1]) - float(cur_delays[step_idx])
                _schedule_step(step_idx + 1, max(0.01, next_wait))
                return
            leftover = tracker.finish_confirm_unconfirmed(did, token)
            if leftover:
                _base.rt._LOG.debug(
                    "VRF write for %s left unconfirmed after confirm reads: %s",
                    did,
                    sorted(leftover),
                )

        _schedule_step(0, float(delays[0]))
    def _sleepy_cloud_http_available(self, did: str) -> bool:
        """Return True when an active, non-standby, non-broken cloud_http transport can reach *did*."""
        stack = getattr(self, "stack", None)
        transports = getattr(stack, "transports", None) if stack is not None else None
        if not transports:
            return False
        router = getattr(stack, "router", None)
        stats_name = getattr(router, "stats_name", None) if router is not None else None
        breakers = getattr(router, "_transport_breakers", None) if router is not None else None
        for t in transports:
            if sa.kind_str(getattr(t, "kind", "")) != "cloud_http":
                continue
            h = getattr(t, "health", None)
            if h is not None and getattr(h, "connected", True) is False:
                continue
            is_sb = getattr(t, "is_standby_for", None)
            if callable(is_sb):
                with contextlib.suppress(Exception):
                    if is_sb(did):
                        continue
            if callable(stats_name) and isinstance(breakers, Mapping):
                tbr = breakers.get(stats_name(t))
                if tbr is not None and str(getattr(getattr(tbr, "state", None), "name", "") or "") == "OPEN":
                    continue
            can_reach = getattr(t, "can_reach", None)
            if callable(can_reach):
                with contextlib.suppress(Exception):
                    if not can_reach(did):
                        continue
            return True
        return False
    def _sleepy_blt_effective_srcs(self, did: str, raw_srcs: Iterable[Any]) -> set[str]:
        """Drop offline or unverified push-only local sources so cloud_http can poll dead/offline blt.* sensors."""
        srcs = {sa.kind_str(s) for s in (raw_srcs or ())}
        if not did.startswith("blt.") or "cloud_http" not in srcs:
            return srcs
        stack = getattr(self, "stack", None)
        transports = getattr(stack, "transports", None) or ()
        if not transports:
            return srcs
        router = getattr(stack, "router", None)
        is_push_active = getattr(router, "is_push_active_for", None) if router is not None else None
        by_kind: dict[str, list[Any]] = {}
        for t in transports:
            by_kind.setdefault(sa.kind_str(t.kind), []).append(t)

        def _transport_active_for_blt(t: Any) -> bool:
            h = getattr(t, "health", None)
            if h is not None and getattr(h, "connected", True) is False:
                return False
            is_sb = getattr(t, "is_standby_for", None)
            if callable(is_sb):
                with contextlib.suppress(Exception):
                    if is_sb(did):
                        return False
            can_reach = getattr(t, "can_reach", None)
            if callable(can_reach):
                with contextlib.suppress(Exception):
                    if not can_reach(did):
                        has_p = getattr(t, "has_push", None)
                        if not (callable(has_p) and bool(has_p(did))):
                            return False
            push_only = getattr(t, "is_push_only_read", None)
            if callable(push_only):
                is_po = False
                with contextlib.suppress(Exception):
                    is_po = bool(push_only(did))
                if is_po:
                    if callable(is_push_active):
                        with contextlib.suppress(Exception):
                            if not bool(is_push_active(t, did)):
                                return False
                    has_vp = getattr(t, "has_verified_push", None)
                    if callable(has_vp):
                        with contextlib.suppress(Exception):
                            return bool(has_vp(did))
                        return False
                    has_p = getattr(t, "has_push", None)
                    if callable(has_p):
                        with contextlib.suppress(Exception):
                            return bool(has_p(did))
                        return False
            return True

        for kind in list(srcs):
            if kind in ("cloud_http", "cloud_mqtt") or kind not in by_kind:
                continue
            if not any(_transport_active_for_blt(t) for t in by_kind[kind]):
                srcs.discard(kind)
        return srcs
    def _passive_cloud_push_active(
        self,
        t: Any,
        did: str,
        router: Any,
        push_active: Callable[[Any, str], bool],
    ) -> bool:
        """Allow verified passive cloud_mqtt push to stay active when pinned to a local path or cloud_http."""
        if push_active(t, did):
            return True
        if sa.kind_str(getattr(t, "kind", "")) != "cloud_mqtt":
            return False
        r_pins = getattr(router, "_pins", None) if router is not None else None
        rt_pins = getattr(self, "pins", None)
        pin_name = (
            (r_pins.get(did) if isinstance(r_pins, Mapping) else None)
            or (rt_pins.get(did) if isinstance(rt_pins, Mapping) else None)
        )
        if not pin_name:
            return False
        pin_base = sa.kind_str(pin_name).split("#", 1)[0]
        if pin_base != "cloud_http" and pin_base not in _base.rt.LOCAL_KINDS:
            return False
        h = getattr(t, "health", None)
        if h is not None and getattr(h, "connected", True) is False:
            return False
        is_sb = getattr(t, "is_standby_for", None)
        if callable(is_sb):
            with contextlib.suppress(Exception):
                if is_sb(did):
                    return False
        if router is not None:
            stats_name = getattr(router, "stats_name", None)
            tname = None
            if callable(stats_name):
                with contextlib.suppress(Exception):
                    tname = stats_name(t)
            t_breakers = getattr(router, "_transport_breakers", None)
            if tname and isinstance(t_breakers, Mapping):
                tbr = t_breakers.get(tname)
                if tbr is not None and str(getattr(getattr(tbr, "state", None), "name", "") or "") == "OPEN":
                    return False
            d_breakers = getattr(router, "_breakers", None)
            if tname and isinstance(d_breakers, Mapping):
                dbr = d_breakers.get((tname, did))
                if dbr is not None and str(getattr(getattr(dbr, "state", None), "name", "") or "") == "OPEN":
                    return False
        return True

    def poke_fast_lan_poll(self, did: str) -> None:
        """Enter short burst cadence after a local write so non-push miio_lan devices sync quickly."""
        if getattr(self, "_stopped", False) or not did:
            return
        state = getattr(self, "_fast_lan_state", None)
        if not isinstance(state, dict):
            state = self._fast_lan_state = {}
        now = _base.rt.time.monotonic()
        active_s = float(getattr(_base.rt, "FAST_LAN_POLL_ACTIVE_S", 5.0))
        burst_s = float(getattr(_base.rt, "FAST_LAN_POLL_BURST_WINDOW_S", 30.0))
        st = state.setdefault(did, {})
        st["burst_until"] = max(float(st.get("burst_until", 0.0)), now + burst_s)
        st["next_due"] = min(float(st.get("next_due", now + active_s)), now + min(2.0, active_s))
        st["fails"] = 0

    def _select_fast_lan_keys(self, did: str, spec: Any) -> list[Any]:
        """Select up to 8 core interactive readable props for lightweight single-packet local UDP reads."""
        if spec is None:
            return []
        from unihome.core.types import PropKey

        services = getattr(spec, "services", None)
        svc_names: dict[int, str] = {}
        if isinstance(services, Mapping):
            for s in services.values():
                siid = getattr(s, "siid", None)
                if isinstance(siid, int):
                    svc_names[siid] = str(getattr(s, "name", "") or "").lower()

        scored: list[tuple[int, int, int, int, Any]] = []
        seen: set[tuple[int, int]] = set()
        for p in spec.iter_props():
            if not getattr(p, "readable", False):
                continue
            pair = (int(p.siid), int(p.piid))
            if pair in seen:
                continue
            if svc_names.get(pair[0], "") in _FAST_LAN_SKIP_SERVICES:
                continue
            seen.add(pair)
            urn_name = str(getattr(getattr(p, "urn", None), "name", "") or "").lower()
            pname = str(getattr(p, "name", "") or "").lower()
            is_core = urn_name in _FAST_LAN_CORE_PROP_NAMES or pname in _FAST_LAN_CORE_PROP_NAMES
            is_writable = bool(getattr(p, "writable", False))
            scored.append((0 if is_core else 1, 0 if is_writable else 1, pair[0], pair[1], PropKey(did, pair[0], pair[1])))
        if not scored:
            return []
        scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        keys = [item[4] for item in scored]
        active_keys_fn = getattr(self, "_active_refresh_keys", None)
        if callable(active_keys_fn):
            try:
                if getattr(active_keys_fn, "__func__", None) is _base.rt.UniHomeRuntime._active_refresh_keys:
                    filtered = active_keys_fn(did, keys, stamp_heavy=False)
                else:
                    filtered = active_keys_fn(did, keys)
                if filtered is not None:
                    keys = filtered
            except Exception:
                pass
        return keys[:_FAST_LAN_MAX_KEYS]

    def _fast_lan_poll_plan(self) -> list[tuple[str, Any, list[Any]]]:
        """Return ``[(did, miio_lan_transport, core_keys)]`` for confirmed non-push mains miio_lan devices."""
        if getattr(self, "_stopped", False) or int(getattr(self, "_poll_interval", 0) or 0) <= 0:
            return []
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
        spec_for = getattr(hub, "spec_for", None)
        if not callable(get_sources) or not callable(spec_for):
            return []
        (
            _wide_push,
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
        if poll_only_if_no_local:
            return []
        lan_transports = [
            t
            for t in local_transports
            if sa.kind_str(getattr(t, "kind", "")) == "miio_lan"
            and getattr(getattr(t, "health", None), "connected", True) is not False
        ]
        if not lan_transports:
            return []

        excluded = getattr(self, "excluded", ()) or ()
        r_pins = getattr(router, "_pins", None) if router is not None else None
        rt_pins = getattr(self, "pins", None)
        stats_name = getattr(router, "stats_name", None) if router is not None else None
        t_breakers = getattr(router, "_transport_breakers", None) if router is not None else None
        d_breakers = getattr(router, "_breakers", None) if router is not None else None
        has_recent_push = getattr(router, "has_recent_push", None)
        fresh = has_recent_push if callable(has_recent_push) else getattr(router, "push_sources", None)
        from unihome.core.device_classify import spec_has_battery

        plan: list[tuple[str, Any, list[Any]]] = []
        for did, info in list(devices_map.items()):
            if did in excluded or info is None or did.startswith("blt."):
                continue
            if _vrf_poll.is_pilot_vrf(did, info):
                continue
            raw_srcs = get_sources(did)
            if not raw_srcs:
                continue
            if _base.rt._is_sleepy_or_passive_device(hub, did, info):
                continue
            spec = spec_for(did)
            if spec is None or spec_has_battery(spec):
                continue
            pin_name = (
                (r_pins.get(did) if isinstance(r_pins, Mapping) else None)
                or (rt_pins.get(did) if isinstance(rt_pins, Mapping) else None)
            )
            if pin_name:
                pin_base = sa.kind_str(pin_name).split("#", 1)[0]
                if pin_base != "miio_lan":
                    continue
            lan_tr = None
            for t in lan_transports:
                tname = None
                if callable(stats_name):
                    with contextlib.suppress(Exception):
                        tname = stats_name(t)
                if pin_name and "#" in str(pin_name) and tname != pin_name:
                    continue
                is_sb = getattr(t, "is_standby_for", None)
                if callable(is_sb):
                    with contextlib.suppress(Exception):
                        if is_sb(did):
                            continue
                if tname and isinstance(t_breakers, Mapping):
                    tbr = t_breakers.get(tname)
                    if tbr is not None and str(getattr(getattr(tbr, "state", None), "name", "") or "") == "OPEN":
                        continue
                if tname and isinstance(d_breakers, Mapping):
                    dbr = d_breakers.get((tname, did))
                    if dbr is not None and str(getattr(getattr(dbr, "state", None), "name", "") or "") == "OPEN":
                        continue
                can_reach = getattr(t, "can_reach", None)
                if callable(can_reach):
                    try:
                        if not can_reach(did):
                            continue
                    except Exception:
                        continue
                unsup_fn = getattr(t, "is_lan_push_unsupported", None)
                if not (callable(unsup_fn) and bool(unsup_fn(did))):
                    continue
                lan_tr = t
                break
            if lan_tr is None:
                continue
            srcs = {sa.kind_str(s) for s in raw_srcs}
            if _wide_push_covers(did, srcs):
                continue
            if any(
                _transport_push_verified(t, did) and _push_active(t, did)
                for k in srcs & per_device.keys()
                for t in per_device[k]
            ):
                continue
            if (
                bool(push_only_per_device)
                and ("cloud_http" in srcs or "cloud_mqtt" in srcs)
                and any(
                    _transport_push_verified(t, did)
                    and self._passive_cloud_push_active(t, did, router, _push_active)
                    for t in push_only_per_device
                )
            ):
                continue
            if callable(fresh) and self._pushed_recently(fresh, did):
                continue
            keys = self._select_fast_lan_keys(did, spec)
            if keys:
                plan.append((did, lan_tr, keys))
        return plan

    def _has_fast_lan_targets(self) -> bool:
        return bool(self._fast_lan_poll_plan())

    def _next_fast_lan_delay(self) -> float:
        steady_s = float(getattr(_base.rt, "FAST_LAN_POLL_STEADY_S", 15.0))
        plan = self._fast_lan_poll_plan()
        if not plan:
            return steady_s
        state = getattr(self, "_fast_lan_state", None)
        if not isinstance(state, dict):
            return steady_s
        now = _base.rt.time.monotonic()
        delays: list[float] = []
        for did, _tr, _keys in plan:
            st = state.get(did)
            if st is None or "next_due" not in st:
                delays.append(steady_s)
            else:
                delays.append(max(0.0, float(st["next_due"]) - now))
        return min(delays) if delays else steady_s

    async def async_poll_fast_lan_once(self) -> int:
        """Poll due confirmed non-push mains miio_lan devices locally over UDP with adaptive cadence."""
        if getattr(self, "_stopped", False):
            return 0
        plan = self._fast_lan_poll_plan()
        state = getattr(self, "_fast_lan_state", None)
        if not isinstance(state, dict):
            state = self._fast_lan_state = {}
        if not plan:
            state.clear()
            return 0
        plan_dids = {did for did, _tr, _keys in plan}
        for stale_did in [d for d in list(state) if d not in plan_dids]:
            state.pop(stale_did, None)
        inflight = getattr(self, "_fast_lan_inflight", None)
        if not isinstance(inflight, set):
            inflight = self._fast_lan_inflight = set()
        now = _base.rt.time.monotonic()
        active_s = float(getattr(_base.rt, "FAST_LAN_POLL_ACTIVE_S", 5.0))
        steady_s = float(getattr(_base.rt, "FAST_LAN_POLL_STEADY_S", 15.0))
        burst_s = float(getattr(_base.rt, "FAST_LAN_POLL_BURST_WINDOW_S", 30.0))

        due: list[tuple[str, Any, list[Any]]] = []
        for did, lan_tr, keys in plan:
            if did in inflight:
                continue
            st = state.get(did)
            if st is None or "next_due" not in st or now >= float(st["next_due"]) - 1e-6:
                due.append((did, lan_tr, keys))
        if not due:
            return 0

        hub = self.hub
        has_store = callable(getattr(hub, "_store", None))
        cached_fn = getattr(hub, "cached", None)
        sem = _base.rt.asyncio.Semaphore(4)
        real_asyncio = sys.modules["asyncio"]

        async def _poll_one(did: str, lan_tr: Any, keys: list[Any]) -> int:
            if getattr(self, "_stopped", False) or did in (getattr(self, "excluded", ()) or ()):
                return 0
            reader = getattr(lan_tr, "get_props", None)
            if not callable(reader):
                return 0
            inflight.add(did)
            try:
                async with sem:
                    read_t0 = sys.modules["time"].monotonic()
                    async with real_asyncio.timeout(5.0):
                        res = await reader(keys)
            except real_asyncio.CancelledError:
                raise
            except Exception as err:
                _base.rt._LOG.debug("fast LAN poll failed for %s: %s", did, type(err).__name__)
                now_err = _base.rt.time.monotonic()
                st = state.setdefault(did, {})
                fails = int(st.get("fails", 0)) + 1
                delay = min(300.0, steady_s * (2 ** min(fails - 1, 5)))
                st["fails"] = fails
                st["next_due"] = now_err + delay
                st["interval"] = delay
                return 0
            finally:
                inflight.discard(did)

            if getattr(self, "_stopped", False) or did in (getattr(self, "excluded", ()) or ()):
                return 0
            now_done = _base.rt.time.monotonic()
            st = state.setdefault(did, {})
            ok_pairs: list[tuple[int, int]] = []
            changed_pairs: list[tuple[int, int]] = []
            prev_vals: dict[tuple[int, int], Any] = st.setdefault("last_values", {})
            _missing = object()
            for pv in res or ():
                k = getattr(pv, "key", None)
                if k is None:
                    continue
                pair = (k.siid, k.piid)
                if has_store:
                    prev = cached_fn(k) if callable(cached_fn) else None
                    stored = hub._store(pv, kind="read", read_t0=read_t0)
                    if getattr(pv, "code", -1) == 0:
                        ok_pairs.append(pair)
                        if stored:
                            cur = cached_fn(k) if callable(cached_fn) else pv
                            cur_val = getattr(cur, "value", getattr(pv, "value", None))
                            if (
                                prev is None
                                or getattr(prev, "code", -1) != 0
                                or getattr(prev, "value", _missing) != cur_val
                            ):
                                changed_pairs.append(pair)
                            prev_vals[pair] = cur_val
                elif getattr(pv, "code", -1) == 0:
                    ok_pairs.append(pair)
                    val = getattr(pv, "value", None)
                    if prev_vals.get(pair, _missing) != val:
                        changed_pairs.append(pair)
                    prev_vals[pair] = val
            if not ok_pairs:
                fails = int(st.get("fails", 0)) + 1
                delay = min(300.0, steady_s * (2 ** min(fails - 1, 5)))
                st["fails"] = fails
                st["next_due"] = now_done + delay
                st["interval"] = delay
                return 0
            st["fails"] = 0
            if changed_pairs:
                st["burst_until"] = max(float(st.get("burst_until", 0.0)), now_done + burst_s)
                with contextlib.suppress(Exception):
                    self._notify_props_batch(did, list(dict.fromkeys(changed_pairs)))
            next_iv = active_s if now_done < float(st.get("burst_until", 0.0)) else steady_s
            st["next_due"] = now_done + next_iv
            st["interval"] = next_iv
            return 1

        counts = await _base.rt.asyncio.gather(*(_poll_one(d, t, ks) for d, t, ks in due))
        return sum(counts)

    def _has_active_verified_push(self, did: str, raw_srcs: Iterable[Any]) -> bool:
        """Return True when *did* already has an active verified push transport or recent push."""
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
            _poll_only_if_no_local,
        ) = self._poll_transport_context()
        srcs = {sa.kind_str(s) for s in (raw_srcs or ())}
        if _wide_push_covers(did, srcs):
            return True


        if any(
            _transport_push_verified(t, did) and _push_active(t, did)
            for k in srcs & per_device.keys()
            for t in per_device[k]
        ):
            return True
        if (
            bool(push_only_per_device)
            and ("cloud_http" in srcs or "cloud_mqtt" in srcs)
            and any(
                _transport_push_verified(t, did)
                and self._passive_cloud_push_active(t, did, router, _push_active)
                for t in push_only_per_device
            )
        ):
            return True
        has_recent_push = getattr(router, "has_recent_push", None)
        fresh = has_recent_push if callable(has_recent_push) else getattr(router, "push_sources", None)
        return bool(callable(fresh) and self._pushed_recently(fresh, did))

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
        now = _base.rt.time.monotonic()
        now_wall = _base.rt.time.time()
        eligible: list[str] = []
        eligible_srcs: dict[str, set[str]] = {}
        sleepy_poll_dids: set[str] = set()
        sleepy_at = getattr(self, "_sleepy_cloud_poll_at", None)
        if sleepy_at is None:
            sleepy_at = self._sleepy_cloud_poll_at = {}
        meter_dids: list[str] = []
        meter_srcs: dict[str, set[str]] = {}
        unpushed_dids: list[str] = []
        local_mips_push_dids: list[str] = []
        vrf_pilot_dids: set[str] = set()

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

        hub_spec_for = getattr(self.hub, "spec_for", None)
        devices_map = self.hub.devices
        for did in list(devices_map):
            raw_srcs = get_sources(did)
            if not raw_srcs or did in self.excluded:
                continue
            srcs = {sa.kind_str(s) for s in raw_srcs}
            info = devices_map.get(did) if isinstance(devices_map, Mapping) else (hub_dev(did) if callable(hub_dev) else None)
            if _wide_push_covers(did, srcs):
                if (
                    not _base.rt._is_sleepy_or_passive_device(self.hub, did, info)
                    and _has_local_mips_push(did, srcs)
                ):
                    backoff = poll_backoff.get(did)
                    if backoff is None or now >= backoff[1]:
                        local_mips_push_dids.append(did)
                if not (did.startswith("blt.") and srcs <= {"cloud_http", "cloud_mqtt"}):
                    continue      # transport-wide push covers every prop of the device
            if (
                poll_interval > 0
                and not poll_only_if_no_local
                and _vrf_poll.is_pilot_vrf(did, info)
                and callable(hub_spec_for)
                and hub_spec_for(did) is not None
            ):
                local_tr, skip_reason = self._vrf_local_transport(did, local_transports, router)
                if local_tr is not None:
                    vrf_pilot_dids.add(did)
                    continue
                self._vrf_tracker().note_skip(skip_reason or "no_local")
            is_sleepy = _base.rt._is_sleepy_or_passive_device(self.hub, did, info)
            sleepy_spec = (
                hub_spec_for(did)
                if is_sleepy and did.startswith("blt.") and callable(hub_spec_for)
                else None
            )
            eff_sleepy_srcs = (
                self._sleepy_blt_effective_srcs(did, srcs)
                if is_sleepy and did.startswith("blt.")
                else srcs
            )
            sleepy_pollable = is_sleepy and _base.rt._sleepy_wifi_cloud_pollable(info, eff_sleepy_srcs, sleepy_spec)
            if is_sleepy and not sleepy_pollable:
                continue
            if sleepy_pollable and not self._sleepy_cloud_http_available(did):
                continue
            backoff = poll_backoff.get(did)
            backed_off = backoff is not None and now < backoff[1]

            fresh_skip = (
                any(
                    _transport_push_verified(t, did) and _push_active(t, did)
                    for k in srcs & per_device.keys()
                    for t in per_device[k]
                )
                or (
                    bool(push_only_per_device)
                    and ("cloud_http" in srcs or "cloud_mqtt" in srcs)
                    and any(
                        _transport_push_verified(t, did)
                        and self._passive_cloud_push_active(t, did, router, _push_active)
                        for t in push_only_per_device
                    )
                )
                or (callable(fresh) and self._pushed_recently(fresh, did))
            )
            if sleepy_pollable:
                if fresh_skip or backed_off:
                    continue
                last_sleepy_at = sleepy_at.get(did)
                if (
                    last_sleepy_at is not None
                    and (now - float(last_sleepy_at)) < _base.rt._SLEEPY_CLOUD_POLL_INTERVAL_S
                ):
                    continue
                sleepy_poll_dids.add(did)
                eligible.append(did)
                eligible_srcs[did] = srcs
                continue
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
                    if filtered is not None:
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
                info = devices_map.get(did) if isinstance(devices_map, Mapping) else (hub_dev(did) if callable(hub_dev) else None)
                model_low = str(getattr(info, "model", "") or "").strip().lower() if info is not None else ""
                is_mains_occ = model_low in _base.rt._MAINS_OCCUPANCY_MODELS

                def _checker_has_key(
                    t: Any,
                    k: Any,
                    _did: str = did,
                    _spec: Any = spec,
                    _is_mains_occ: bool = is_mains_occ,
                ) -> bool:
                    max_age_s: float | None = None
                    if sa.kind_str(t.kind) == "esphome_mesh":
                        prop_obj = _spec.prop(k.siid, k.piid) if hasattr(_spec, "prop") else None
                        pname = str(getattr(getattr(prop_obj, "urn", None), "name", "") or getattr(prop_obj, "name", "") or "").lower()
                        if pname in _base.rt._OCCUPANCY_PROP_NAMES or (_is_mains_occ and (k.siid, k.piid) == (2, 1)):
                            max_age_s = 300.0
                    if max_age_s is not None:
                        try:
                            return bool(t.has_pushed_key(_did, k.siid, k.piid, max_age_s=max_age_s))
                        except TypeError:
                            pass
                    return bool(t.has_pushed_key(_did, k.siid, k.piid))

                missing_keys = [
                    k
                    for k in rkeys
                    if not any(_checker_has_key(t, k) for t in active_checkers)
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
                    if filtered is not None:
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
                if reason == "stale":
                    if (now - float(catchup_at.get(did, 0.0) or 0.0)) < poll_fresh_s * 0.85:
                        continue
                    cu_info = (
                        devices_map.get(did)
                        if isinstance(devices_map, Mapping)
                        else (hub_dev(did) if callable(hub_dev) else None)
                    )
                    cu_proto = str(getattr(cu_info, "protocol", "") or "").strip().lower() if cu_info is not None else ""
                    cu_model = str(getattr(cu_info, "model", "") or "").strip().lower() if cu_info is not None else ""
                    if cu_proto in ("mesh", "ble_mesh") and cu_model not in _base.rt._MAINS_OCCUPANCY_MODELS:
                        from unihome.core.device_classify import extract_telemetry_sensor_keys

                        need_keys = extract_telemetry_sensor_keys(did, spec, need_keys)
                        if not need_keys:
                            continue
                catchup_jobs.append((did, need_keys))

        vrf_targets = (
            self._vrf_collect_targets(
                local_transports,
                router,
                only_dids=vrf_pilot_dids,
                poll_only_if_no_local=poll_only_if_no_local,
                stamp_heavy=False,
            )
            if vrf_pilot_dids
            else []
        )
        if not eligible and not meter_jobs and not unpushed_jobs and not catchup_jobs and not vrf_targets:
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
                if spec is not None and (did in sleepy_poll_dids or _is_cloud_routed(did, srcs)):
                    rkeys = [PropKey(did, p.siid, p.piid) for p in spec.iter_props() if p.readable]
                    if callable(active_keys_fn):
                        filtered = active_keys_fn(did, rkeys)
                        if filtered is not None:
                            rkeys = filtered
                    if rkeys:
                        if did in sleepy_poll_dids:
                            sleepy_at[did] = now
                        cloud_eligible_dids.append(did)
                        all_cloud_keys.extend(rkeys)
                else:
                    el_info = (
                        devices_map.get(did)
                        if isinstance(devices_map, Mapping)
                        else (hub_dev(did) if callable(hub_dev) else None)
                    )
                    el_proto = str(getattr(el_info, "protocol", "") or "").strip().lower() if el_info is not None else ""
                    el_model = str(getattr(el_info, "model", "") or "").strip().lower() if el_info is not None else ""
                    if (
                        did not in sleepy_poll_dids
                        and el_proto in ("mesh", "ble_mesh")
                        and el_model not in _base.rt._MAINS_OCCUPANCY_MODELS
                        and bool((getattr(self.hub, "_did_values", None) or {}).get(did))
                    ):
                        from unihome.core.device_classify import extract_telemetry_sensor_keys

                        sens_keys = extract_telemetry_sensor_keys(did, spec)
                        if callable(active_keys_fn) and sens_keys:
                            filtered_s = active_keys_fn(did, sens_keys)
                            if filtered_s is not None:
                                sens_keys = filtered_s
                        if sens_keys:
                            non_batched_meter_jobs.append((did, sens_keys))
                        continue
                    if did in sleepy_poll_dids:
                        sleepy_at[did] = now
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
            for did in eligible:
                if did in sleepy_poll_dids:
                    sleepy_at[did] = now
            non_batched_eligible = eligible
            non_batched_meter_jobs = meter_jobs

        sem = _base.rt.asyncio.Semaphore(4)

        def _back_off(did: str) -> None:
            prev = poll_backoff.get(did)
            fails = (prev[0] if prev is not None else 0) + 1
            base = max(15.0, float(poll_interval or 60))
            delay = min(1800.0, base * (2 ** min(fails - 1, 5)))
            poll_backoff[did] = (fails, _base.rt.time.monotonic() + delay)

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
                _base.rt._LOG.debug("poll notify for %s failed", did)

        async def _run_poll_op(fn_call: Any, label: str, ok_ret: int, did: str) -> int:
            async with sem:
                try:
                    res = await fn_call()
                except Exception as e:
                    _base.rt._LOG.debug("%s of %s failed: %s", label, did, type(e).__name__)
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
                _base.rt._LOG.debug("batched cloud poll failed: %s", type(e).__name__)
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
            seen_dids: set[str] = set()
            for group, count_ok in (
                (cloud_eligible_dids, True),
                (cloud_meter_dids, False),
                (cloud_unpushed_dids, False),
            ):
                for did in group:
                    if did in seen_dids:
                        continue
                    seen_dids.add(did)
                    pvs = by_did.get(did, ())
                    if pvs and not any(getattr(pv, "code", -1) == 0 for pv in pvs):
                        _back_off(did)
                        continue
                    poll_backoff.pop(did, None)
                    _notify_read(did, pvs)
                    if count_ok:
                        ok_count += 1
            return ok_count

        def _poll_one(did: str) -> Any:
            return _run_poll_op(lambda: self.hub.refresh(did), "poll", 1, did)

        def _meter_one(did: str, keys: list[Any]) -> Any:
            meter_at[did] = _base.rt.time.monotonic()
            return _run_poll_op(lambda: self.hub.get_props(keys), "meter read", 0, did)

        def _catchup_one(did: str, keys: list[Any]) -> Any:
            catchup_at[did] = _base.rt.time.monotonic()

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
        if vrf_targets:
            ops.append(self._run_vrf_targets(vrf_targets))
        if not ops:
            return 0
        results = await _base.rt.asyncio.gather(*ops)
        return sum(results)
    def _meter_stale(self, key: Any, now: float, max_age: float) -> bool:
        """True when ``key`` has no cached value newer than ``max_age`` seconds."""
        cached = getattr(getattr(self, "hub", None), "cached", None)
        cur = cached(key) if callable(cached) else None
        ts = getattr(cur, "ts", None)
        return (
            isinstance(ts, bool)
            or not isinstance(ts, (int, float))
            or not math.isfinite(ts)
            or (now - float(ts)) >= max_age
        )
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
            h = getattr(t, "health", None)
            if h is not None and getattr(h, "connected", True) is False:
                continue
            is_sb = getattr(t, "is_standby_for", None)
            if callable(is_sb):
                with contextlib.suppress(Exception):
                    if is_sb(did):
                        continue
            has_p = getattr(t, "has_push", None)
            if callable(has_p):
                with contextlib.suppress(Exception):
                    if has_p(did):
                        return True
        return False
    @staticmethod
    def _pushed_recently(fresh: Any, did: str) -> bool:
        try:
            return bool(fresh(did))
        except Exception:
            return False
