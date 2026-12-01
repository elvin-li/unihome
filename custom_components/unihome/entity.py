"""Base entity and the per-entry entity manager (push model, no coordinator)."""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity

from .const import PLATFORMS
from .stack_adapter import kind_str

if TYPE_CHECKING:
    from .runtime import UniHomeRuntime

_LOG = logging.getLogger(__name__)

EntityFactory = Callable[["UniHomeRuntime", Any, Any, bool], Entity]

SPEC_MISSING_KEY = "spec_missing"


def spec_missing_desc() -> Any:
    """Diagnostic sensor for a device whose spec could not be fetched (backlog P1-10).

    The device keeps its HA device entry and availability; this entity says why it has no
    other entities and carries the model and urn a user needs for a report.
    """
    from unihome.core.entities import EntityDesc, Platform

    return EntityDesc(platform=Platform.SENSOR, key=SPEC_MISSING_KEY, name="Spec missing", siid=0,
                      options={"diagnostic": SPEC_MISSING_KEY})


def role_ref(desc: Any, role: str) -> tuple[int, int] | None:
    r = (getattr(desc, "props", None) or {}).get(role)
    if r is None:
        return None
    return int(r.siid), int(r.piid)


LINK_STATS = ("last_seen", "path", "latency", "failed")


def link_descs(info: Any) -> list[Any]:
    """Diagnostic link statistics for one device (option ``link_stats``)."""
    from unihome.core.entities import EntityDesc, Platform

    names = {"last_seen": "Last seen", "path": "Active path", "latency": "Path latency",
             "failed": "Failed requests", "rssi": "Signal strength"}
    stats = list(LINK_STATS)
    if isinstance((getattr(info, "extra", None) or {}).get("rssi"), (int, float)):
        stats.append("rssi")
    return [EntityDesc(platform=Platform.SENSOR, key=f"link_{k}", name=names[k], siid=0,
                       options={"diagnostic": "link", "stat": k}) for k in stats]


class UniHomeEntity(Entity):
    """One HA entity backed by one core ``EntityDesc``."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, rt: UniHomeRuntime, info: Any, desc: Any, use_device_name: bool = False) -> None:
        self.rt = rt
        self.did: str = info.did
        self.desc = desc
        self._attr_unique_id = f"{info.did}_{desc.key}"
        self._attr_name = None if use_device_name else desc.name
        self._attr_device_info = rt.device_info(info)
        self._attr_entity_registry_enabled_default = not getattr(desc, "disabled", False)
        cat = (getattr(desc, "options", None) or {}).get("entity_category")
        if cat == "config" and kind_str(getattr(desc, "platform", "")) in ("sensor", "binary_sensor", "event"):
            cat = "diagnostic"
        if cat in ("config", "diagnostic"):
            try:
                from homeassistant.const import EntityCategory

                self._attr_entity_category = EntityCategory(cat)
            except Exception:
                pass
        self._refs = {role_ref(desc, r) for r in (desc.props or {})}
        self._refs.discard(None)
        self._sorted_refs = tuple(sorted(self._refs))
        self._last_snap: tuple[bool, tuple[tuple[type, Any], ...]] | None = None

    def _state_snapshot(self) -> tuple[bool, tuple[tuple[type, Any], ...]]:
        vals = tuple((type(v), v) for v in (self.rt.value(self.did, s, p) for s, p in self._sorted_refs))
        return (self.available, vals)

    # ---- push

    async def async_added_to_hass(self) -> None:
        self._last_snap = self._state_snapshot()
        self.async_on_remove(self.rt.subscribe(self.did, self._on_push))

    @callback
    def _on_push(self, kind: str, payload: Any) -> None:
        if kind == "prop" and payload is not None and payload not in self._refs:
            return
        if kind == "event":
            if self._handle_event(payload):
                self.async_write_ha_state()
            return
        snap = self._state_snapshot()
        # Forced full refresh (payload is None on "prop", e.g. display option change or initial read)
        # and ref-less diagnostic entities always write; targeted prop/avail/device pushes skip no-op writes.
        if (kind in ("avail", "device") or (kind == "prop" and payload is not None)) and self._sorted_refs:
            if self._last_snap is not None and snap == self._last_snap:
                return
        elif kind == "avail" and not self._sorted_refs:
            if self._last_snap is not None and snap[0] == self._last_snap[0]:
                return
        self._last_snap = snap
        self.async_write_ha_state()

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
        return self.rt.value(self.did, *ref)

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

    def prange(self, role: str) -> tuple[float, float, float | None] | None:
        """(min, max, step) of a role's spec value range, if the spec has one."""
        ref = role_ref(self.desc, role)
        spec = self.rt.hub.spec_for(self.did) if ref is not None else None
        p = spec.prop(*ref) if spec is not None else None
        r = getattr(p, "value_range", None)
        if r is None:
            return None
        return float(r.min), float(r.max), (float(r.step) if r.step else None)

    # Backlog P0-10: value labels in the user's language (display only; rules use spec text)
    def labels(self, role: str = "value") -> list[tuple[Any, str]]:
        tr = self.desc_opts.get("value_labels") if role == "value" else None
        lst = self.vlist(role)
        if not tr:
            return lst
        return [(v, str(tr.get(v, d))) for v, d in lst]

    def label_of(self, role: str, value: Any) -> str | None:
        for v, d in self.labels(role):
            if v == value:
                return d
        return None

    def lookup_label(self, role: str, label: str) -> Any:
        want = label.strip().lower()
        for v, d in self.labels(role):
            if d.strip().lower() == want:
                return v
        return self.lookup(role, label)

    def describe(self, role: str, value: Any) -> str | None:
        for v, d in self.vlist(role):
            if v == value:
                return d
        return None

    def lookup(self, role: str, description: str) -> Any:
        want = description.strip().lower()
        for v, d in self.vlist(role):
            if d.strip().lower() == want:
                return v
        raise ValueError(f"{description!r} is not a valid option")

    async def async_set_roles(self, values: Mapping[str, Any]) -> None:
        out: dict[tuple[int, int], Any] = {}
        for role, v in values.items():
            ref = role_ref(self.desc, role)
            if ref is not None:
                out[ref] = v
        if out:
            await self.rt.async_set(self.did, out)

    async def async_run_action(self, role: str, params: Iterable[Any] = ()) -> Any:
        ref = (getattr(self.desc, "actions", None) or {}).get(role)
        if ref is None:
            return None
        return await self.rt.async_action(self.did, int(ref.siid), int(ref.aiid), tuple(params))

    def has_action(self, role: str) -> bool:
        return role in (getattr(self.desc, "actions", None) or {})


class EntityManager:
    """Turns hub devices into entities, adding new ones as devices appear."""

    def __init__(self, rt: UniHomeRuntime) -> None:
        self.rt = rt
        self._adders: dict[str, tuple[Callable[[list[Entity]], None], EntityFactory]] = {}
        # descriptions waiting for their platform module to be set up
        self._pending: dict[str, list[tuple[Any, Any, bool]]] = {}
        self.known: set[str] = set()
        self.by_device: dict[str, int] = {}
        self.descs: dict[str, list[Any]] = {}        # did -> descriptions with an entity
        self.objects: dict[str, Entity] = {}         # unique id -> entity object

    def forget(self, did: str) -> list[Entity]:
        """Drop everything known about ``did``; returns its live entity objects."""
        descs = self.descs.pop(did, [])
        self.by_device.pop(did, None)
        ents = []
        for d in descs:
            uid = f"{did}_{d.key}"
            self.known.discard(uid)
            ent = self.objects.pop(uid, None)
            if ent is not None:
                ents.append(ent)
        for platform, items in list(self._pending.items()):
            self._pending[platform] = [p for p in items if getattr(p[0][1], "did", None) != did]
        return ents

    def entity_rows(self, did: str) -> list[dict[str, Any]]:
        """Panel rows: the core description plus the HA ``entity_id`` once HA assigned one."""
        out = []
        for d in self.descs.get(did, ()):
            uid = f"{did}_{d.key}"
            ent = self.objects.get(uid)
            platform = "sensor" if (d.options or {}).get("binary_text") else kind_str(d.platform)
            row = {"key": d.key, "platform": platform, "name": d.name,
                   "primary": bool(getattr(d, "primary", False)),
                   "entity_id": getattr(ent, "entity_id", None) if ent is not None else None,
                   "device_class": d.device_class, "unit": d.unit,
                   "disabled": bool(getattr(d, "disabled", False))}
            cat = (getattr(d, "options", None) or {}).get("entity_category")
            if cat:
                row["entity_category"] = cat
            disp = self.rt.display_row(did, d)
            if disp is not None:
                row["display"] = disp
            out.append(row)
        return out

    async def _descriptions(self, did: str) -> list[Any]:
        descs = await self.rt.localize(did, await self._raw_descriptions(did))
        return self.rt.apply_display(did, descs)

    async def _raw_descriptions(self, did: str) -> list[Any]:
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
            from unihome.core.entities import Platform, ir_remote_desc, is_ir_remote_model
            from unihome.transports.gateway_root.converters.mgl03 import is_mgl03, mgl03_entities

            if is_ir_remote_model(info.model) and not any(d.platform == Platform.REMOTE for d in descs):
                descs.insert(0, ir_remote_desc(info.name or "IR Remote"))
            if is_mgl03(info.model):
                seen_keys = {d.key for d in descs}
                has_alarm = any(d.platform == Platform.ALARM_CONTROL_PANEL for d in descs)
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
        return descs

    @callback
    def register(self, platform: str, add: Callable[[list[Entity]], None], factory: EntityFactory) -> None:
        self._adders[platform] = (add, factory)
        pend = self._pending.pop(platform, None)
        if pend:
            ents = [e for e in (self._make(factory, *p) for p in pend) if e is not None]
            for e in ents:
                self.objects[e.unique_id] = e
            if ents:
                add(ents)

    @staticmethod
    def _make(factory: EntityFactory, rt_info: tuple[Any, Any], desc: Any, use_dev: bool) -> Entity | None:
        try:
            return factory(rt_info[0], rt_info[1], desc, use_dev)
        except Exception:
            _LOG.exception("bad entity %s", getattr(desc, "key", "?"))
            return None

    async def async_add_device(self, did: str) -> int:
        info = self.rt.hub.device(did)
        if info is None or did in self.rt.excluded:
            return 0
        try:
            descs = await self._descriptions(did)
        except Exception:
            _LOG.exception("cannot build entities for %s", did)
            return 0
        if not descs and self.rt.hub.spec_for(did) is None:
            # Keep devices whose MIoT spec failed to resolve visible via a diagnostic entity.
            descs = [spec_missing_desc()]
        if self.rt.option("link_stats"):
            descs = list(descs) + link_descs(info)
        by_platform: dict[str, list[Entity]] = {}
        primary_done = False
        added = 0
        for desc in descs:
            platform = kind_str(desc.platform)
            if desc.options.get("binary_text") and platform == "binary_sensor":
                platform = "sensor"
            if platform not in PLATFORMS:
                continue  # a platform this HA build has no module for
            uid = f"{did}_{desc.key}"
            if uid in self.known:
                continue
            is_aux = (getattr(desc, "options", None) or {}).get("entity_category") in ("config", "diagnostic")
            use_dev = bool(getattr(desc, "primary", False)) and not is_aux and not primary_done
            primary_done = primary_done or use_dev
            self.known.add(uid)
            self.descs.setdefault(did, []).append(desc)
            added += 1
            if platform in self._adders:
                ent = self._make(self._adders[platform][1], (self.rt, info), desc, use_dev)
                if ent is not None:
                    self.objects[uid] = ent
                    by_platform.setdefault(platform, []).append(ent)
            else:
                self._pending.setdefault(platform, []).append(((self.rt, info), desc, use_dev))
        for platform, ents in by_platform.items():
            self._adders[platform][0](ents)
        self.by_device[did] = self.by_device.get(did, 0) + added
        return added


async def async_setup_platform_entities(hass: Any, entry: Any, async_add_entities: Any,
                                        platform: str, factory: EntityFactory) -> None:
    """Shared ``async_setup_entry`` body of every platform module."""
    rt: UniHomeRuntime = entry.runtime_data
    rt.manager.register(platform, async_add_entities, factory)
