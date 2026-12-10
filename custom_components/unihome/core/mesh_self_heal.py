"""BLE Mesh factory-reset self-healing engine for accidentally reset switches & relays."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
import contextlib
from dataclasses import dataclass, field
import inspect
import ipaddress
import json
import logging
import re
import time
from typing import Any

from .. import _util
from . import stack_adapter as sa

_LOG = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_GATEWAY_MODEL_TOKENS = (
    "router.rd08",
    "router.be",
    ".gateway.",
    ".wifispeaker.",
    ".soundbox.",
    "xiaomi.hub.",
)
_FLEX_ENABLED_VAL_RE = re.compile(r"^(?:on|open|enable|enabled|1|true)$", re.I)
_DEFAULT_POWER_PROP_RE = re.compile(r"^(?:default|default[-_]?power[-_]?on[-_]?state)$")
_NEG_CACHE_TTL_S = 3600.0
_MAC_COOLDOWN_S = 60.0

RpcSender = Callable[[str, str, str, dict[str, Any], float], Awaitable[dict[str, Any]]]


@dataclass(slots=True)
class KnownDeviceSnapshot:
    """Captured identity and configuration for a known BLE/Mesh device."""

    old_did: str
    mac: str
    model: str
    name: str
    room: str
    home: str
    had_flex_on: bool = False
    power_on_prop: tuple[int, int, Any] | None = None
    entity_map: dict[tuple[str, str], str] = field(default_factory=dict)


@dataclass(slots=True)
class GatewayScanHit:
    """One unprovisioned device sighting reported by a Xiaomi BLE Mesh gateway."""

    gw_did: str
    gw_name: str
    gw_ip: str
    gw_token: str
    scan_did: str
    pdid: int
    raw_mac: str
    norm_mac: str
    rssi: int


def _valid_ipv4(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        addr = ipaddress.ip_address(s)
    except ValueError:
        return ""
    return s if isinstance(addr, ipaddress.IPv4Address) and addr.is_private else ""


def _valid_token(raw: Any) -> str:
    s = str(raw or "").strip()
    return s if _TOKEN_RE.fullmatch(s) else ""


def _looks_like_mesh_gateway(model: str) -> bool:
    ml = str(model or "").lower()
    return any(tok in ml for tok in _GATEWAY_MODEL_TOKENS)


def _send_miio_rpc_sync(
    ip: str, token: str, method: str, params: dict[str, Any], timeout: float
) -> dict[str, Any]:
    from unihome.transports.gateway_root.root import _send_miio_udp_sync

    raw_params = json.dumps(params, ensure_ascii=False)
    last_err = ""
    for attempt in range(2):
        res = _send_miio_udp_sync(ip, token, method, raw_params, timeout)
        if res.exit_code == 0 and res.stdout:
            try:
                body = json.loads(res.stdout)
                if isinstance(body, dict):
                    return body
            except ValueError:
                pass
        last_err = res.stderr or f"exit={res.exit_code}"
        if attempt == 0 and ("timed out" in last_err.lower() or "timeout" in last_err.lower()):
            time.sleep(0.12)
            continue
        break
    return {"error": {"code": -1, "message": last_err or "miio rpc failed"}}


async def _default_rpc_sender(
    ip: str, token: str, method: str, params: dict[str, Any], timeout: float
) -> dict[str, Any]:
    return await asyncio.to_thread(_send_miio_rpc_sync, ip, token, method, params, timeout)


def _is_unsupported_rpc_error(reply: Mapping[str, Any]) -> bool:
    err = reply.get("error")
    if not isinstance(err, Mapping):
        if isinstance(err, str):
            low = err.lower()
            return "-32601" in low or "method not found" in low or "not support" in low
        return False
    code = err.get("code")
    msg = str(err.get("message") or "").lower()
    return code in (-32601, -4001) or "method not found" in msg or "not support" in msg


def _is_flex_currently_on(cur: Any) -> bool:
    if cur is None or isinstance(cur, bool):
        return bool(cur)
    if isinstance(cur, (int, float)):
        return cur == 1
    return bool(_FLEX_ENABLED_VAL_RE.match(str(cur).strip()))


def _find_default_power_prop(spec: Any, cur_val_fn: Callable[[int, int], Any]) -> tuple[int, int, Any] | None:
    if spec is None:
        return None
    for svc in (getattr(spec, "services", None) or {}).values():
        for p in (getattr(svc, "properties", None) or {}).values():
            if not getattr(p, "writable", False):
                continue
            p_norm = str(getattr(p, "name", "") or "").replace("_", "-").lower()
            if not _DEFAULT_POWER_PROP_RE.match(p_norm):
                continue
            siid = int(getattr(p, "siid", getattr(svc, "siid", 0)))
            piid = int(getattr(p, "piid", 0))
            val = cur_val_fn(siid, piid)
            if val is not None:
                return (siid, piid, val)
    return None


class MeshResetSelfHealer:
    """Detects factory-reset BLE Mesh devices and restores them into Xiaomi Cloud & HA."""

    def __init__(
        self,
        runtime: Any,
        *,
        rpc_fn: RpcSender | None = None,
        poll_delays: tuple[float, ...] = (5.0, 6.0, 7.0, 8.0),
        rescan_delay_s: float = 2.0,
        config_retry_delay_s: float = 2.0,
    ) -> None:
        self.runtime = runtime
        self._rpc_fn: RpcSender = rpc_fn or _default_rpc_sender
        self._poll_delays = tuple(float(x) for x in poll_delays)
        self._rescan_delay_s = float(rescan_delay_s)
        self._config_retry_delay_s = float(config_retry_delay_s)
        self._lock = asyncio.Lock()
        self._neg_cache: dict[str, float] = {}
        self._mac_cooldown: dict[str, float] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=20)
        self._snapshots: dict[str, KnownDeviceSnapshot] = {}

    def history_list(self) -> list[dict[str, Any]]:
        """Return recent self-heal recovery records (newest first)."""
        return list(reversed(self._history))

    def _entity_suffix(self, ent_entry: Any, did: str) -> str:
        uid = str(getattr(ent_entry, "unique_id", "") or "")
        for prefix in (f"{did}_", f"{did}:", f"{did}-", f"{did}."):
            if uid.startswith(prefix):
                return uid[len(prefix):]
        return uid or str(getattr(ent_entry, "entity_id", "") or "")

    def refresh_known_snapshots(self) -> dict[str, KnownDeviceSnapshot]:
        """Snapshot all known BLE/Mesh devices keyed by normalized MAC address."""
        from ..runtime import find_switch_flex_prop, room_of

        rt = self.runtime
        hass = getattr(rt, "hass", None)
        dev_reg = None
        area_reg = None
        ent_reg = None
        if hass is not None:
            with contextlib.suppress(Exception):
                from homeassistant.helpers import (
                    area_registry as ar,
                    device_registry as dr,
                    entity_registry as er,
                )

                dev_reg = dr.async_get(hass)
                area_reg = ar.async_get(hass)
                ent_reg = er.async_get(hass)

        snaps: dict[str, KnownDeviceSnapshot] = dict(self._snapshots)
        candidates: list[Any] = list(getattr(rt.hub, "devices", {}).values())
        acct = getattr(rt, "account", None)
        if acct is not None and callable(getattr(acct, "devices", None)):
            seen_dids = {str(getattr(d, "did", "")) for d in candidates}
            for d in acct.devices() or ():
                if str(getattr(d, "did", "")) not in seen_dids:
                    candidates.append(d)

        auto_flex = bool(rt.option("auto_enable_switch_flex_mode", False)) if callable(getattr(rt, "option", None)) else False
        lookup_ha_dev = getattr(rt, "_lookup_ha_device", None)

        for info in candidates:
            did = str(getattr(info, "did", "") or "")
            if not did or did.startswith("group."):
                continue
            mac = _util.norm_mac_colon(getattr(info, "mac", "") or "")
            if not mac:
                continue
            model = str(getattr(info, "model", "") or "")
            name = str(getattr(info, "name", "") or did).strip() or did
            extra = getattr(info, "extra", None)
            home = str(extra.get("home") or "") if isinstance(extra, Mapping) else ""
            room = room_of(info) or ""

            entity_map: dict[tuple[str, str], str] = {}
            if dev_reg is not None and callable(lookup_ha_dev):
                ha_dev = lookup_ha_dev(dev_reg, did)
                if ha_dev is not None:
                    if getattr(ha_dev, "name_by_user", None):
                        name = str(ha_dev.name_by_user).strip() or name
                    if area_reg is not None and getattr(ha_dev, "area_id", None):
                        area = area_reg.async_get_area(ha_dev.area_id)
                        if area is not None and getattr(area, "name", None):
                            room = str(area.name).strip() or room
                    if ent_reg is not None:
                        with contextlib.suppress(Exception):
                            from homeassistant.helpers import entity_registry as er

                            for e in er.async_entries_for_device(ent_reg, ha_dev.id, include_disabled_entities=True):
                                entity_map[(str(e.domain), self._entity_suffix(e, did))] = str(e.entity_id)

            spec = rt.hub.spec_for(did) if hasattr(rt.hub, "spec_for") else None
            val_fn = getattr(rt, "value", None)
            had_flex_on = auto_flex
            flex_hit = find_switch_flex_prop(spec, model)
            if flex_hit is not None and callable(val_fn):
                cur_flex = val_fn(did, flex_hit[0], flex_hit[1])
                if cur_flex is not None:
                    had_flex_on = _is_flex_currently_on(cur_flex) or auto_flex
            power_prop = _find_default_power_prop(
                spec,
                (lambda s, p, _fn=val_fn, _d=did: _fn(_d, s, p))
                if callable(val_fn)
                else (lambda _s, _p: None),
            )
            prev = snaps.get(mac)
            if prev is not None and prev.old_did == did:
                had_flex_on = had_flex_on or prev.had_flex_on
                power_prop = power_prop or prev.power_on_prop
                if not room and prev.room:
                    room = prev.room
                if not entity_map and prev.entity_map:
                    entity_map = prev.entity_map
            snaps[mac] = KnownDeviceSnapshot(
                old_did=did,
                mac=mac,
                model=model,
                name=name,
                room=room,
                home=home,
                had_flex_on=had_flex_on,
                power_on_prop=power_prop,
                entity_map=entity_map,
            )
        self._snapshots = snaps
        return snaps

    def _candidate_gateways(self) -> list[tuple[str, str, str, str]]:
        """Return ``[(did, name, ip, token), ...]`` for online Xiaomi BLE Mesh gateways."""
        rt = self.runtime
        now = time.monotonic()
        by_did: dict[str, tuple[str, str, str, str]] = {}

        def _consider(raw_obj: Any) -> None:
            if isinstance(raw_obj, Mapping):
                did = str(raw_obj.get("did") or "")
                model = str(raw_obj.get("model") or "")
                name = str(raw_obj.get("name") or did)
                ip = _valid_ipv4(raw_obj.get("localip") or raw_obj.get("ip"))
                token = _valid_token(raw_obj.get("token"))
            else:
                did = str(getattr(raw_obj, "did", "") or "")
                model = str(getattr(raw_obj, "model", "") or "")
                name = str(getattr(raw_obj, "name", "") or did)
                ip = _valid_ipv4(getattr(raw_obj, "ip", ""))
                token = _valid_token(getattr(raw_obj, "token", ""))
            if not did or not ip or not token or not _looks_like_mesh_gateway(model):
                return
            neg_until = self._neg_cache.get(did, 0.0)
            if neg_until > now:
                return
            if did not in by_did:
                by_did[did] = (did, name, ip, token)

        for info in getattr(rt.hub, "devices", {}).values():
            _consider(info)
        acct = getattr(rt, "account", None)
        if acct is not None:
            acct_data = getattr(acct, "data", None)
            if isinstance(acct_data, Mapping):
                for raw in acct_data.get("devices") or ():
                    _consider(raw)
            if callable(getattr(acct, "devices", None)):
                for info in acct.devices() or ():
                    _consider(info)
        return list(by_did.values())

    async def async_scan_gateways(self) -> dict[str, list[GatewayScanHit]]:
        """Poll ``miIO.miot_scan_device`` across LAN BLE Mesh gateways."""
        gateways = self._candidate_gateways()
        if not gateways:
            return {}
        sem = asyncio.Semaphore(4)
        hits_by_mac: dict[str, list[GatewayScanHit]] = {}

        async def _scan_one(did: str, name: str, ip: str, token: str) -> None:
            async with sem:
                reply = await self._rpc_fn(
                    ip,
                    token,
                    "miIO.miot_scan_device",
                    {"connect_type": 16, "rssi_threshold": -95, "time_offset": 180, "limit_num": 16},
                    1.6,
                )
            if _is_unsupported_rpc_error(reply):
                self._neg_cache[did] = time.monotonic() + _NEG_CACHE_TTL_S
                return
            rows = reply.get("result")
            if not isinstance(rows, list):
                return
            for r in rows:
                if not isinstance(r, Mapping):
                    continue
                raw_mac = str(r.get("mac") or "").strip()
                norm_mac = _util.norm_mac_colon(raw_mac)
                scan_did = str(r.get("did") or "").strip()
                pdid = int(r.get("pdid") or 0)
                if not norm_mac or not scan_did:
                    continue
                rssi = int(r.get("rssi") if r.get("rssi") is not None else -75)
                hits_by_mac.setdefault(norm_mac, []).append(
                    GatewayScanHit(
                        gw_did=did,
                        gw_name=name,
                        gw_ip=ip,
                        gw_token=token,
                        scan_did=scan_did,
                        pdid=pdid,
                        raw_mac=raw_mac,
                        norm_mac=norm_mac,
                        rssi=rssi,
                    )
                )

        await asyncio.gather(*(_scan_one(d, n, ip, tok) for d, n, ip, tok in gateways))
        for lst in hits_by_mac.values():
            lst.sort(key=lambda h: h.rssi, reverse=True)
        return hits_by_mac

    async def _provision_via_best_gateway(self, hits: list[GatewayScanHit]) -> GatewayScanHit | None:
        for hit in hits[:2]:
            reply = await self._rpc_fn(
                hit.gw_ip,
                hit.gw_token,
                "miIO.miot_bind_device",
                {
                    "connect_type": 16,
                    "list": [{"did": hit.scan_did, "mac": hit.raw_mac, "pdid": hit.pdid}],
                },
                3.0,
            )
            if "error" in reply:
                _LOG.debug(
                    "miIO.miot_bind_device via %s failed for %s: %s",
                    hit.gw_name,
                    hit.norm_mac,
                    reply.get("error"),
                )
                continue
            res = reply.get("result")
            unknown_dev = res.get("unknown_dev") if isinstance(res, Mapping) else None
            if isinstance(unknown_dev, list) and hit.scan_did in [str(x) for x in unknown_dev]:
                continue
            return hit
        return None

    async def _refresh_and_find_did(
        self, mac: str, old_did: str
    ) -> tuple[str, Any | None]:
        rt = self.runtime
        acct = getattr(rt, "account", None)
        if acct is None or not callable(getattr(acct, "async_refresh_devices_incremental", None)):
            return old_did, rt.hub.device(old_did)

        delays = self._poll_delays or (5.0, 6.0, 7.0, 8.0)
        restored_info: Any | None = None
        restored_did = old_did
        for idx, wait_s in enumerate(delays):
            if getattr(rt, "_stopped", False):
                break
            if wait_s > 0:
                await asyncio.sleep(wait_s)
            sync_res = await acct.async_refresh_devices_incremental()
            matched = None
            for d in acct.devices() or ():
                if _util.norm_mac_colon(getattr(d, "mac", "") or "") == mac:
                    matched = d
                    break
            if matched is not None:
                restored_info = matched
                restored_did = str(getattr(matched, "did", "") or old_did)
                updated_keys = int((sync_res or {}).get("updated_keys") or 0)
                if restored_did != old_did or updated_keys > 0 or idx == len(delays) - 1:
                    break
        return restored_did, restored_info

    async def _restore_runtime_and_ha(
        self,
        snap: KnownDeviceSnapshot,
        restored_did: str,
        restored_info: Any | None,
    ) -> None:
        rt = self.runtime
        acct = getattr(rt, "account", None)

        if acct is not None:
            apply_acc = getattr(rt.stack, "apply_account", None)
            if callable(apply_acc):
                cloud_fn = getattr(acct, "cloud", None)
                session = cloud_fn() if callable(cloud_fn) else None
                with contextlib.suppress(Exception):
                    n_params = len(inspect.signature(apply_acc).parameters)
                    if n_params >= 2:
                        await sa.maybe_await(apply_acc(None, session))
                    elif n_params == 1:
                        await sa.maybe_await(apply_acc(None))
                    else:
                        await sa.maybe_await(apply_acc())
            elif callable(getattr(rt, "invalidate_ble_cache", None)):
                rt.invalidate_ble_cache()

        ble = getattr(getattr(rt, "stack", None), "ble", None)
        unknown_seen = getattr(ble, "_unknown_seen", None)
        if isinstance(unknown_seen, dict):
            unknown_seen.pop(snap.mac, None)
            unknown_seen.pop(snap.mac.upper(), None)

        orig_cloud_name = str(getattr(restored_info, "name", "") or "") if restored_info is not None else ""
        if restored_info is not None and callable(getattr(rt.hub, "merge_devices", None)):
            if getattr(restored_info, "name", "") and snap.name:
                restored_info.name = snap.name
            extra = getattr(restored_info, "extra", None)
            if isinstance(extra, dict) and snap.room:
                extra["room"] = snap.room
            if isinstance(extra, dict) and snap.home:
                extra.setdefault("home", snap.home)
            with contextlib.suppress(Exception):
                rt.hub.merge_devices(None, [restored_info])

        hub_info = rt.hub.device(restored_did) if hasattr(rt.hub, "device") else None
        if hub_info is not None:
            if snap.name:
                hub_info.name = snap.name
            if isinstance(getattr(hub_info, "extra", None), dict) and snap.room:
                hub_info.extra["room"] = snap.room

        if acct is not None:
            if snap.room and callable(getattr(acct, "async_record_device_room", None)):
                with contextlib.suppress(Exception):
                    await acct.async_record_device_room(restored_did, snap.room, snap.home)
            api = getattr(acct, "api", None)
            if (
                api is not None
                and callable(getattr(api, "_call", None))
                and snap.name
                and restored_info is not None
                and orig_cloud_name != snap.name
            ):
                with contextlib.suppress(Exception):
                    await api._call("/v2/device/set_device_nick", {"did": restored_did, "name": snap.name})

        excluded = getattr(rt, "excluded", set())
        if restored_did != snap.old_did:
            hub_devs = getattr(rt.hub, "devices", None)
            if isinstance(hub_devs, dict):
                hub_devs.pop(snap.old_did, None)
        if restored_did not in excluded and callable(getattr(rt, "async_add_device", None)):
            with contextlib.suppress(Exception):
                await rt.async_add_device(restored_did, force_retry=True)

        hass = getattr(rt, "hass", None)
        if hass is None:
            return
        try:
            from homeassistant.helpers import (
                area_registry as ar,
                device_registry as dr,
                entity_registry as er,
            )

            dev_reg = dr.async_get(hass)
            area_reg = ar.async_get(hass)
            ent_reg = er.async_get(hass)
        except Exception:
            return

        area_id = None
        if snap.room:
            area = area_reg.async_get_or_create(snap.room)
            area_id = getattr(area, "id", None)

        lookup_ha_dev = getattr(rt, "_lookup_ha_device", None)
        new_dev = lookup_ha_dev(dev_reg, restored_did) if callable(lookup_ha_dev) else None
        if new_dev is not None:
            kw: dict[str, Any] = {}
            if snap.name and not getattr(new_dev, "name_by_user", None):
                kw["name_by_user"] = snap.name
            if area_id is not None and getattr(new_dev, "area_id", None) != area_id:
                kw["area_id"] = area_id
            if kw:
                with contextlib.suppress(Exception):
                    dev_reg.async_update_device(new_dev.id, **kw)

        if restored_did != snap.old_did:
            old_dev = lookup_ha_dev(dev_reg, snap.old_did) if callable(lookup_ha_dev) else None
            if old_dev is not None:
                same_ha_dev = new_dev is not None and old_dev.id == new_dev.id
                old_uid_prefixes = (
                    f"{snap.old_did}_",
                    f"{snap.old_did}:",
                    f"{snap.old_did}-",
                    f"{snap.old_did}.",
                )
                with contextlib.suppress(Exception):
                    for oe in list(er.async_entries_for_device(ent_reg, old_dev.id, include_disabled_entities=True)):
                        uid = str(getattr(oe, "unique_id", "") or "")
                        if not same_ha_dev or uid == snap.old_did or uid.startswith(old_uid_prefixes):
                            ent_reg.async_remove(oe.entity_id)
                    if not same_ha_dev:
                        dev_reg.async_remove_device(old_dev.id)
            if new_dev is not None and snap.entity_map:
                with contextlib.suppress(Exception):
                    for ne in list(er.async_entries_for_device(ent_reg, new_dev.id, include_disabled_entities=True)):
                        want_eid = snap.entity_map.get((str(ne.domain), self._entity_suffix(ne, restored_did)))
                        if want_eid and ne.entity_id != want_eid and ent_reg.async_get(want_eid) is None:
                            ent_reg.async_update_entity(ne.entity_id, new_entity_id=want_eid)

    async def _restore_switch_settings(
        self, snap: KnownDeviceSnapshot, restored_did: str
    ) -> bool:
        from ..runtime import find_switch_flex_prop

        rt = self.runtime
        flex_applied = getattr(rt, "_flex_applied", None)
        if isinstance(flex_applied, set):
            flex_applied.discard(snap.old_did)
            flex_applied.discard(restored_did)

        spec = rt.hub.spec_for(restored_did) if hasattr(rt.hub, "spec_for") else None
        if spec is None and hasattr(rt.hub, "ensure_spec"):
            with contextlib.suppress(Exception):
                spec = await rt.hub.ensure_spec(restored_did)

        flex_ok = False
        want_flex = snap.had_flex_on or (
            bool(rt.option("auto_enable_switch_flex_mode", False))
            if callable(getattr(rt, "option", None))
            else False
        )
        flex_hit = find_switch_flex_prop(spec, snap.model) if want_flex else None
        if flex_hit is not None and callable(getattr(rt, "async_set", None)):
            siid, piid, target_val = flex_hit
            for attempt in range(2):
                try:
                    await rt.async_set(restored_did, {(siid, piid): target_val})
                    if isinstance(flex_applied, set):
                        flex_applied.add(restored_did)
                    flex_ok = True
                    break
                except Exception:
                    if attempt == 0 and self._config_retry_delay_s > 0:
                        await asyncio.sleep(self._config_retry_delay_s)
                        continue
                    _LOG.debug("self-heal flex restore failed for %s", restored_did, exc_info=True)

        if snap.power_on_prop is not None and callable(getattr(rt, "async_set", None)):
            p_siid, p_piid, p_val = snap.power_on_prop
            with contextlib.suppress(Exception):
                await rt.async_set(restored_did, {(p_siid, p_piid): p_val})

        return flex_ok

    async def async_check_and_heal(
        self, *, target_mac: str = "", force: bool = False
    ) -> dict[str, Any]:
        """Scan LAN gateways for reset known BLE Mesh devices, re-bind, and restore state."""
        rt = self.runtime
        if getattr(rt, "_stopped", False):
            return {"ok": False, "healed_count": 0, "healed": []}
        acct = getattr(rt, "account", None)
        if acct is None or getattr(acct, "api", None) is None:
            return {"ok": False, "reason": "not_logged_in", "healed_count": 0, "healed": []}

        norm_target = _util.norm_mac_colon(target_mac) if target_mac else ""
        async with self._lock:
            snaps = self.refresh_known_snapshots()
            if not snaps:
                return {"ok": True, "healed_count": 0, "healed": []}

            hits_by_mac = await self.async_scan_gateways()
            if norm_target and norm_target in snaps and norm_target not in hits_by_mac:
                for _ in range(2):
                    if self._rescan_delay_s > 0:
                        await asyncio.sleep(self._rescan_delay_s)
                    hits_by_mac = await self.async_scan_gateways()
                    if norm_target in hits_by_mac:
                        break

            now = time.monotonic()
            healed: list[dict[str, Any]] = []
            for mac, hits in hits_by_mac.items():
                if norm_target and mac != norm_target:
                    continue
                snap = snaps.get(mac)
                if snap is None:
                    continue
                if not force and (now - self._mac_cooldown.get(mac, -999.0)) < _MAC_COOLDOWN_S:
                    continue
                self._mac_cooldown[mac] = now
                chosen = await self._provision_via_best_gateway(hits)
                if chosen is None:
                    continue
                restored_did, restored_info = await self._refresh_and_find_did(mac, snap.old_did)
                await self._restore_runtime_and_ha(snap, restored_did, restored_info)
                flex_ok = await self._restore_switch_settings(snap, restored_did)
                entry = {
                    "ts": int(time.time()),
                    "mac": mac,
                    "old_did": snap.old_did,
                    "did": restored_did,
                    "name": snap.name,
                    "room": snap.room,
                    "gateway": chosen.gw_name,
                    "flex_restored": flex_ok,
                    "ok": True,
                }
                self._history.append(entry)
                healed.append(entry)
                _LOG.info(
                    "Self-healed reset BLE Mesh device %s (%s -> %s) via %s (room=%s, flex=%s)",
                    snap.name,
                    snap.old_did,
                    restored_did,
                    chosen.gw_name,
                    snap.room,
                    flex_ok,
                )

            if healed and not getattr(rt, "_stopped", False) and callable(getattr(rt, "panel_push", None)):
                with contextlib.suppress(Exception):
                    rt.panel_push("devices", rt.devices_payload())
            return {
                "ok": True,
                "scanned_unprovisioned": len(hits_by_mac),
                "healed_count": len(healed),
                "healed": healed,
                "history": self.history_list(),
            }
