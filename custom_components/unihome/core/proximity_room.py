"""Proximity room resolution for newly added roomless BLE and BLE Mesh devices."""
from __future__ import annotations

import contextlib
import math
import re
import time
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from .. import _util
from ..const import DOMAIN

_NORM_ROOM_RE = re.compile(r"[\s_\-·・/\\()（）]+")


def _finite_rssi(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        fval = float(raw)
        if math.isfinite(fval):
            return fval
    return None


def is_ble_or_mesh_device(info: Any) -> bool:
    """True when ``info`` represents a BLE or BLE Mesh leaf device (not a virtual group)."""
    if info is None:
        return False
    did = str(getattr(info, "did", "") or "")
    if not did or did.startswith("group."):
        return False
    proto = str(getattr(info, "protocol", "") or "").strip().lower()
    if proto == "mesh_group":
        return False
    if did.startswith("blt.") or proto in ("ble", "bt", "mesh", "ble_mesh"):
        return True
    model = str(getattr(info, "model", "") or "").lower()
    urn = str(getattr(info, "urn", "") or "").lower()
    return ".ble." in model or ".mesh." in model or ":ble" in urn or ":mesh" in urn


def _norm_room_key(name: str) -> str:
    s = _NORM_ROOM_RE.sub("", str(name or "").strip().lower())
    for suffix in ("房间", "room"):
        if len(s) > len(suffix) and s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    if len(s) >= 3 and s.endswith("室") and not s.endswith(("浴室", "画室", "琴室", "茶室", "暗室")):
        s = s[:-1]
    return s


def canonicalize_xiaomi_room(candidate_room: str, account: Any, hass: Any = None) -> tuple[str, str]:
    """Match *candidate_room* to an existing Xiaomi Account room name/home when possible."""
    cand = str(candidate_room or "").strip()
    if not cand:
        return "", ""
    rooms_fn = getattr(account, "known_rooms", None) if account is not None else None
    pairs: list[tuple[str, str]] = list(rooms_fn()) if callable(rooms_fn) else []
    default_home = next((h for _r, h in pairs if h), "")
    for rname, hname in pairs:
        if rname.casefold() == cand.casefold():
            return rname, hname or default_home
    cand_key = _norm_room_key(cand)
    if cand_key:
        for rname, hname in pairs:
            if _norm_room_key(rname) == cand_key:
                return rname, hname or default_home
    if not default_home and account is not None:
        homes = (getattr(account, "data", None) or {}).get("homes") or ()
        for h in homes:
            if isinstance(h, Mapping) and h.get("name"):
                default_home = str(h["name"]).strip()
                break
    return cand, default_home


def _iter_adapters(rt: Any) -> list[Any]:
    out: list[Any] = []
    seen: set[int] = set()

    def _add(adp: Any) -> None:
        if (
            adp is not None
            and id(adp) not in seen
            and (callable(getattr(adp, "_obs_map_for", None)) or callable(getattr(adp, "proxy_observations", None)))
        ):
            seen.add(id(adp))
            out.append(adp)

    pool = getattr(rt, "mesh_pool", None)
    if pool is not None:
        _add(getattr(pool, "adapter", None))
    stack = getattr(rt, "stack", None)
    _add(getattr(stack, "ble", None))
    for _name, tr in _router_transports(rt):
        _add(getattr(tr, "adapter", None))
        tr_pool = getattr(tr, "pool", None)
        if tr_pool is not None:
            _add(getattr(tr_pool, "adapter", None))
    return out


def _router_transports(rt: Any) -> list[tuple[Any, Any]]:
    fn = getattr(rt, "_router_transports", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            return list(fn())
    router = getattr(getattr(rt, "stack", None), "router", None)
    trs = getattr(router, "transports", None)
    if isinstance(trs, Mapping):
        return list(trs.items())
    return []


def _get_obs_map(adp: Any, key: str) -> Mapping[str, Any] | None:
    obs_fn = getattr(adp, "_obs_map_for", None)
    if callable(obs_fn):
        return obs_fn(key)
    pub_fn = getattr(adp, "proxy_observations", None)
    return pub_fn(key) if callable(pub_fn) else None


def _accumulate_adapter_scores(
    adapters: list[Any],
    mac: str,
    did: str,
    cutoff: float,
    scores: dict[str, float],
) -> None:
    for adp in adapters:
        for k in (mac, did):
            if not k:
                continue
            obs_map = _get_obs_map(adp, k)
            if not obs_map:
                continue
            for node_id, obs in obs_map.items():
                if not node_id or getattr(obs, "last_seen", 0.0) < cutoff:
                    continue
                rssi = _finite_rssi(getattr(obs, "rssi_ewma", None))
                if rssi is None:
                    rssi = _finite_rssi(getattr(obs, "last_rssi", None))
                if rssi is None:
                    continue
                if node_id not in scores or rssi > scores[node_id]:
                    scores[node_id] = rssi


def _collect_proxy_rssi(rt: Any, mac: str, did: str, *, max_age_s: float = 600.0) -> dict[str, float]:
    """Return ``{proxy_key: rssi}`` combining BleAdapter EWMA observations and 0x1828 Mesh candidates."""
    scores: dict[str, float] = {}
    cutoff = time.monotonic() - max_age_s
    _accumulate_adapter_scores(_iter_adapters(rt), mac, did, cutoff, scores)

    norm_mac = _util.norm_mac_colon(mac)
    pool = getattr(rt, "mesh_pool", None)
    cands = getattr(pool, "_candidates", None) if pool is not None else None
    if norm_mac and isinstance(cands, Mapping):
        for (pkey, bmac), cand in cands.items():
            if not pkey or getattr(cand, "last_seen", 0.0) < cutoff:
                continue
            if _util.norm_mac_colon(str(bmac)) != norm_mac:
                continue
            rssi = _finite_rssi(getattr(cand, "ema_rssi", None))
            if rssi is None:
                rssi = _finite_rssi(getattr(cand, "rssi", None))
            if rssi is None:
                continue
            if pkey not in scores or rssi > scores[pkey]:
                scores[pkey] = rssi
    return scores


def _ha_device_room(dev_reg: Any, area_reg: Any, dev: Any) -> str:
    if dev_reg is None or area_reg is None or dev is None:
        return ""
    aid = getattr(dev, "area_id", None)
    if not aid:
        return ""
    area = area_reg.async_get_area(aid)
    return str(getattr(area, "name", "") or "").strip() if area is not None else ""


def _device_room_by_did(rt: Any, dev_reg: Any, area_reg: Any, did: str, info: Any = None) -> str:
    if dev_reg is not None and area_reg is not None:
        lookup = getattr(rt, "_lookup_ha_device", None)
        dev = lookup(dev_reg, did) if callable(lookup) else None
        if dev is not None:
            r = _ha_device_room(dev_reg, area_reg, dev)
            if r:
                return r
    if info is not None:
        extra = getattr(info, "extra", None) or {}
        r = extra.get("room") or extra.get("room_name")
        if r:
            return str(r).strip()
    return ""


def _esphome_proxy_room(rt: Any, proxy_key: str, dev_reg: Any, area_reg: Any) -> str:
    """Find HA area assigned to ESPHome proxy node *proxy_key*."""
    if dev_reg is None or area_reg is None or not proxy_key or proxy_key == "local":
        return ""
    esp = getattr(rt, "esphome", None)
    want_mac = ""
    want_hosts: set[str] = set()
    want_names: set[str] = {proxy_key.strip().lower()}
    if esp is not None:
        rt_node = (getattr(esp, "_nodes", None) or {}).get(proxy_key)
        spec = getattr(rt_node, "spec", None)
        dinfo = getattr(rt_node, "device_info", None) or {}
        if not dinfo and callable(getattr(esp, "device_info", None)):
            with contextlib.suppress(Exception):
                dinfo = esp.device_info(proxy_key) or {}
        raw_mac = dinfo.get("mac_address") or dinfo.get("mac") or getattr(spec, "mac", "")
        if raw_mac:
            want_mac = _util.norm_mac_colon(str(raw_mac))
        for fld in (
            dinfo.get("name"),
            dinfo.get("friendly_name"),
            getattr(spec, "host", None),
            getattr(spec, "name", None),
            getattr(spec, "node_id", None),
        ):
            if fld:
                s = str(fld).strip().lower()
                want_hosts.add(s)
                want_names.add(s)

    flat_mac = want_mac.replace(":", "").lower() if want_mac else ""
    if want_mac:
        idents = {
            (DOMAIN, f"esphome:{want_mac.upper()}"),
            (DOMAIN, f"esphome_{flat_mac}"),
            (DOMAIN, f"esphome_{want_mac.lower()}"),
            ("esphome", flat_mac),
        }
        conns = {("mac", want_mac.lower())}
        get_devs = getattr(dev_reg, "async_get_devices", None)
        if callable(get_devs):
            for d in get_devs(identifiers=idents):
                if r := _ha_device_room(dev_reg, area_reg, d):
                    return r
            for d in get_devs(connections=conns):
                if r := _ha_device_room(dev_reg, area_reg, d):
                    return r
        else:
            fn = getattr(dev_reg, "async_get_device", None)
            if callable(fn):
                for ident in (
                    (DOMAIN, f"esphome:{want_mac.upper()}"),
                    (DOMAIN, f"esphome_{flat_mac}"),
                    (DOMAIN, f"esphome_{want_mac.lower()}"),
                    ("esphome", flat_mac),
                ):
                    d = fn(identifiers={ident})
                    if r := _ha_device_room(dev_reg, area_reg, d):
                        return r

    want_names_norm = {n.replace("-", "_") for n in want_names}
    for d in _util.iter_device_entries(dev_reg):
        if not getattr(d, "area_id", None):
            continue
        if want_mac:
            for c_kind, c_val in getattr(d, "connections", ()) or ():
                if str(c_kind) == "mac" and _util.norm_mac_colon(str(c_val)) == want_mac:
                    if r := _ha_device_room(dev_reg, area_reg, d):
                        return r
        for _i_dom, i_val in getattr(d, "identifiers", ()) or ():
            iv = str(i_val or "").strip().lower()
            if iv in want_hosts or (flat_mac and iv.endswith(flat_mac)):
                if r := _ha_device_room(dev_reg, area_reg, d):
                    return r
        dname = str(getattr(d, "name_by_user", None) or getattr(d, "name", "") or "").strip().lower()
        if dname and (dname in want_names or dname.replace("-", "_") in want_names_norm):
            if r := _ha_device_room(dev_reg, area_reg, d):
                return r
    return ""


def _nearby_device_vote(
    rt: Any,
    *,
    target_did: str,
    receiver_key: str,
    target_rssi: float,
    dev_reg: Any,
    area_reg: Any,
    is_gateway: bool = False,
) -> str:
    """Majority-vote a room from already-placed peer devices nearest on *receiver_key*."""
    votes: dict[str, float] = {}
    hub = getattr(rt, "hub", None)
    devices = (getattr(hub, "devices", None) or {}).values()
    if is_gateway:
        for peer in devices:
            pdid = getattr(peer, "did", "")
            if not pdid or pdid == target_did:
                continue
            if str(getattr(peer, "parent_did", "") or "") != receiver_key:
                continue
            proom = _device_room_by_did(rt, dev_reg, area_reg, pdid, peer)
            if not proom:
                continue
            p_extra = getattr(peer, "extra", None) or {}
            prssi = _finite_rssi(p_extra.get("rssi"))
            if prssi is not None:
                weight = 1.0 / (1.0 + abs(prssi - target_rssi) / 8.0)
            else:
                weight = 0.6
            votes[proom] = votes.get(proom, 0.0) + weight
    else:
        adapters = _iter_adapters(rt)
        cutoff = time.monotonic() - 600.0
        cands_by_mac: dict[str, dict[str, float]] = {}
        pool = getattr(rt, "mesh_pool", None)
        cands = getattr(pool, "_candidates", None) if pool is not None else None
        if isinstance(cands, Mapping):
            for (pkey, bmac), cand in cands.items():
                if not pkey or getattr(cand, "last_seen", 0.0) < cutoff:
                    continue
                nmac = _util.norm_mac_colon(str(bmac))
                if not nmac:
                    continue
                rssi = _finite_rssi(getattr(cand, "ema_rssi", None))
                if rssi is None:
                    rssi = _finite_rssi(getattr(cand, "rssi", None))
                if rssi is None:
                    continue
                by_p = cands_by_mac.setdefault(nmac, {})
                if pkey not in by_p or rssi > by_p[pkey]:
                    by_p[pkey] = rssi
        if not adapters and not cands_by_mac:
            return ""
        for peer in devices:
            pdid = getattr(peer, "did", "")
            if not pdid or pdid == target_did or not is_ble_or_mesh_device(peer):
                continue
            pmac = str(getattr(peer, "mac", "") or "")
            pscores: dict[str, float] = {}
            if adapters:
                _accumulate_adapter_scores(adapters, pmac, pdid, cutoff, pscores)
            if pmac and cands_by_mac:
                if by_p := cands_by_mac.get(_util.norm_mac_colon(pmac)):
                    for pkey, rssi in by_p.items():
                        if pkey not in pscores or rssi > pscores[pkey]:
                            pscores[pkey] = rssi
            if not pscores:
                continue
            best_node, best_val = max(pscores.items(), key=lambda kv: kv[1])
            if best_node != receiver_key:
                continue
            proom = _device_room_by_did(rt, dev_reg, area_reg, pdid, peer)
            if not proom:
                continue
            weight = 1.0 / (1.0 + abs(best_val - target_rssi) / 8.0)
            votes[proom] = votes.get(proom, 0.0) + weight
    if not votes:
        return ""
    return max(votes.items(), key=lambda kv: kv[1])[0]


def _best_gateway_receiver(rt: Any, info: Any) -> tuple[str, float] | None:
    """Return ``(gateway_did, rssi)`` for the strongest rooted gateway/central hub receiving *info*."""
    did = str(getattr(info, "did", "") or "")
    best: tuple[str, float] | None = None
    for _name, tr in _router_transports(rt):
        bridge = getattr(tr, "bridge", tr)
        gw_fn = getattr(bridge, "_gateway_did", None)
        b_devs = getattr(bridge, "devices", None)
        if not callable(gw_fn) or not isinstance(b_devs, Mapping):
            continue
        bdev = b_devs.get(did)
        if bdev is None:
            continue
        gw_did = gw_fn()
        if not gw_did:
            continue
        raw_rssi = (getattr(bdev, "extra", None) or {}).get("rssi")
        rssi = _finite_rssi(raw_rssi)
        if rssi is None:
            rssi = -75.0
        if best is None or rssi > best[1]:
            best = (str(gw_did), rssi)
    if best is None:
        pdid = str(getattr(info, "parent_did", "") or "").strip()
        if pdid and pdid != did and pdid != "0":
            raw_rssi = (getattr(info, "extra", None) or {}).get("rssi")
            rssi = _finite_rssi(raw_rssi)
            if rssi is None:
                rssi = -80.0
            best = (pdid, rssi)
    return best


def resolve_nearest_ble_mesh_room(rt: Any, info: Any) -> tuple[str, str, str] | None:
    """Infer ``(room_name, home_name, reason)`` for a roomless BLE/BLE Mesh device, else None."""
    if not is_ble_or_mesh_device(info):
        return None
    hass = getattr(rt, "hass", None)
    did = str(getattr(info, "did", "") or "")
    mac = str(getattr(info, "mac", "") or "")
    dev_reg = area_reg = None
    if hass is not None:
        with contextlib.suppress(Exception):
            from homeassistant.helpers import area_registry as ar, device_registry as dr

            dev_reg = dr.async_get(hass)
            area_reg = ar.async_get(hass)

    proxy_scores = _collect_proxy_rssi(rt, mac, did)
    best_remote = max(
        ((k, v) for k, v in proxy_scores.items() if k != "local"),
        key=lambda kv: kv[1],
        default=None,
    )

    proxy_room = ""
    proxy_rssi = -999.0
    proxy_why = ""
    if best_remote is not None:
        best_p, proxy_rssi = best_remote
        proxy_room = _esphome_proxy_room(rt, best_p, dev_reg, area_reg)
        if proxy_room:
            proxy_why = f"proxy:{best_p} ({proxy_rssi:.0f} dBm)"
        else:
            proxy_room = _nearby_device_vote(
                rt,
                target_did=did,
                receiver_key=best_p,
                target_rssi=proxy_rssi,
                dev_reg=dev_reg,
                area_reg=area_reg,
            )
            if proxy_room:
                proxy_why = f"nearby@{best_p} ({proxy_rssi:.0f} dBm)"

    gw_room = ""
    gw_rssi = -999.0
    gw_why = ""
    gw_hit = _best_gateway_receiver(rt, info)
    if gw_hit is not None:
        gw_did, gw_rssi = gw_hit
        gw_info = rt.hub.device(gw_did) if getattr(rt, "hub", None) is not None else None
        gw_room = _device_room_by_did(rt, dev_reg, area_reg, gw_did, gw_info)
        if gw_room:
            gw_why = f"gateway:{gw_did} ({gw_rssi:.0f} dBm)"
        else:
            gw_room = _nearby_device_vote(
                rt,
                target_did=did,
                receiver_key=gw_did,
                target_rssi=gw_rssi,
                dev_reg=dev_reg,
                area_reg=area_reg,
                is_gateway=True,
            )
            if gw_room:
                gw_why = f"siblings@{gw_did}"

    chosen_room = ""
    chosen_why = ""
    if proxy_room and gw_room:
        if proxy_rssi >= gw_rssi:
            chosen_room, chosen_why = proxy_room, proxy_why
        else:
            chosen_room, chosen_why = gw_room, gw_why
    elif proxy_room:
        chosen_room, chosen_why = proxy_room, proxy_why
    elif gw_room:
        chosen_room, chosen_why = gw_room, gw_why
    elif "local" in proxy_scores:
        local_rssi = proxy_scores["local"]
        local_room = _nearby_device_vote(
            rt,
            target_did=did,
            receiver_key="local",
            target_rssi=local_rssi,
            dev_reg=dev_reg,
            area_reg=area_reg,
        )
        if local_room:
            chosen_room, chosen_why = local_room, f"nearby@local ({local_rssi:.0f} dBm)"

    if not chosen_room:
        return None
    xm_room, xm_home = canonicalize_xiaomi_room(chosen_room, getattr(rt, "account", None), hass)
    return (xm_room or chosen_room, xm_home, chosen_why)


def predict_nearest_room_for_mac(rt: Any, mac: str, *, is_mesh: bool = False) -> tuple[str, str, str] | None:
    """Predict ``(room_name, home_name, reason)`` for a newly spotted BLE/Mesh MAC."""
    norm = _util.norm_mac_colon(mac)
    if not norm:
        return None
    stub = SimpleNamespace(
        did=f"cand_{norm}",
        model="",
        name="",
        mac=norm,
        protocol="ble_mesh" if is_mesh else "ble",
        urn="",
        parent_did=None,
        extra={},
    )
    return resolve_nearest_ble_mesh_room(rt, stub)
