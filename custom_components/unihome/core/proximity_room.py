"""Proximity room resolution for newly added roomless BLE and BLE Mesh devices."""
from __future__ import annotations



import contextlib
import math
import re
import time
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core

from .. import _util
from ..const import DOMAIN

try:
    _prc = get_native_core()
    _NATIVE_NORM_PROXY_KEY = getattr(_prc, "proximity_normalize_proxy_key", None)
    _NATIVE_NORM_ROOM_KEY = getattr(_prc, "proximity_normalize_room_key", None)
except NativeKernelUnavailableError:
    _NATIVE_NORM_PROXY_KEY = None
    _NATIVE_NORM_ROOM_KEY = None
_NORM_ROOM_RE = re.compile(r"[\s_\-·・/\\()（）]+")
_PROXY_MIN_VOTE_RSSI = -88.0
def _norm_proxy_key(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if _NATIVE_NORM_PROXY_KEY is not None:
        return _NATIVE_NORM_PROXY_KEY(s)
    norm = _util.norm_mac_colon(s)
    return norm if norm else s.lower()
def _finite_rssi(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        fval = float(raw)
        if math.isfinite(fval):
            return fval
    return None
_NON_BLE_MESH_PROTOCOLS = frozenset({
    "mesh_group", "wifi", "lan", "zigbee", "matter", "thread", "homekit", "esphome", "haier", "sgcc", "csg",
})
def is_ble_or_mesh_device(info: Any) -> bool:
    """True when ``info`` represents a BLE or BLE Mesh leaf device (not a Wi-Fi/IP or virtual group device)."""
    if info is None:
        return False
    if isinstance(info, Mapping):
        did = str(info.get("did") or "")
        proto = str(info.get("protocol") or "").strip().lower()
        ip = str(info.get("localip") or info.get("ip") or "").strip()
        model = str(info.get("model") or "").lower()
        urn = str(info.get("urn") or "").lower()
    else:
        did = str(getattr(info, "did", "") or "")
        proto = str(getattr(info, "protocol", "") or "").strip().lower()
        ip = str(getattr(info, "ip", "") or "").strip()
        model = str(getattr(info, "model", "") or "").lower()
        urn = str(getattr(info, "urn", "") or "").lower()
    if not did or did.startswith("group.") or proto in _NON_BLE_MESH_PROTOCOLS:
        return False
    if ip and ip != "0.0.0.0":
        return False
    if did.startswith("blt.") or proto in ("ble", "bt", "mesh", "ble_mesh"):
        return True
    return ".ble." in model or ".mesh." in model or ":ble" in urn or ":mesh" in urn
def _norm_room_key(name: str) -> str:
    if _NATIVE_NORM_ROOM_KEY is not None:
        return _NATIVE_NORM_ROOM_KEY(str(name or ""))
    s = _NORM_ROOM_RE.sub("", str(name or "").strip().lower())
    for suffix in ("房间", "room"):
        if len(s) > len(suffix) and s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    if len(s) >= 3 and s.endswith("室") and not s.endswith(("浴室", "画室", "琴室", "茶室", "暗室")):
        s = s[:-1]
    return s
def canonicalize_xiaomi_room(
    candidate_room: str,
    account: Any,
    hass: Any = None,
    *,
    preferred_home: str = "",
) -> tuple[str, str]:
    """Match *candidate_room* to an existing Xiaomi Account room name/home, rejecting multi-home ambiguity."""
    _ = hass
    cand = str(candidate_room or "").strip()
    if not cand:
        return "", ""
    pref = str(preferred_home or "").strip()
    rooms_fn = getattr(account, "known_rooms", None) if account is not None else None
    pairs: list[tuple[str, str]] = list(rooms_fn()) if callable(rooms_fn) else []
    all_homes: list[str] = []
    seen_homes: set[str] = set()
    for _r, h in pairs:
        if h and h not in seen_homes:
            seen_homes.add(h)
            all_homes.append(h)
    if account is not None:
        for h_row in (getattr(account, "data", None) or {}).get("homes") or ():
            if isinstance(h_row, Mapping) and h_row.get("name"):
                hname = str(h_row["name"]).strip()
                if hname and hname not in seen_homes:
                    seen_homes.add(hname)
                    all_homes.append(hname)
    default_home = all_homes[0] if len(all_homes) == 1 else ""

    scoped_pairs = (
        [(r, h) for r, h in pairs if h.casefold() == pref.casefold()]
        if pref
        else pairs
    )
    exact_matches = [(r, h) for r, h in scoped_pairs if r.casefold() == cand.casefold()]
    matches = exact_matches
    if not matches:
        cand_key = _norm_room_key(cand)
        if cand_key:
            matches = [(r, h) for r, h in scoped_pairs if _norm_room_key(r) == cand_key]

    if pref:
        if matches:
            return matches[0][0], matches[0][1] or pref
        return cand, pref

    if matches:
        matched_homes = {h for _r, h in matches if h}
        if len(matched_homes) > 1:
            return "", ""
        chosen_home = next(iter(matched_homes), default_home)
        return matches[0][0], chosen_home

    if len(all_homes) > 1:
        return "", ""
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
def _index_pool_candidates(pool: Any, cutoff: float) -> dict[str, dict[str, float]]:
    """Pre-index ``pool._candidates`` as ``{norm_mac: {proxy_key: best_rssi}}``."""
    cands_by_mac: dict[str, dict[str, float]] = {}
    cands = getattr(pool, "_candidates", None) if pool is not None else None
    if not isinstance(cands, Mapping):
        return cands_by_mac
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
    return cands_by_mac
def _collect_proxy_rssi(
    rt: Any,
    mac: str,
    did: str,
    *,
    max_age_s: float = 600.0,
    adapters: list[Any] | None = None,
    cands_by_mac: Mapping[str, Mapping[str, float]] | None = None,
    cutoff: float | None = None,
) -> dict[str, float]:
    """Return ``{proxy_key: rssi}`` combining BleAdapter EWMA, pool device RSSI, and 0x1828 candidates."""
    scores: dict[str, float] = {}
    eff_cutoff = (time.monotonic() - max_age_s) if cutoff is None else cutoff
    _accumulate_adapter_scores(
        _iter_adapters(rt) if adapters is None else adapters,
        mac,
        did,
        eff_cutoff,
        scores,
    )

    norm_mac = _util.norm_mac_colon(mac)
    pool = getattr(rt, "mesh_pool", None)
    dev_rssi = getattr(pool, "_device_proxy_rssi", None) if pool is not None else None
    if isinstance(dev_rssi, Mapping):
        for dkey in dict.fromkeys(k for k in (did, norm_mac, mac) if k):
            pmap = dev_rssi.get(dkey)
            if not isinstance(pmap, Mapping):
                continue
            for pkey, sample in pmap.items():
                if not pkey or getattr(sample, "last_seen", 0.0) < eff_cutoff:
                    continue
                rssi = _finite_rssi(getattr(sample, "ema_rssi", None))
                if rssi is None:
                    rssi = _finite_rssi(getattr(sample, "rssi", None))
                if rssi is not None and (pkey not in scores or rssi > scores[pkey]):
                    scores[pkey] = rssi

    if norm_mac:
        if cands_by_mac is not None:
            if by_p := cands_by_mac.get(norm_mac):
                for pkey, rssi in by_p.items():
                    if pkey not in scores or rssi > scores[pkey]:
                        scores[pkey] = rssi
        else:
            cands = getattr(pool, "_candidates", None) if pool is not None else None
            if isinstance(cands, Mapping):
                for (pkey, bmac), cand in cands.items():
                    if not pkey or getattr(cand, "last_seen", 0.0) < eff_cutoff:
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
    """Find HA area assigned to ESPHome or SSH router BLE proxy node *proxy_key*."""
    if not proxy_key or proxy_key == "local":
        return ""
    rble = _util.attached_sub(rt, "_router_ble", "router_ble")
    short_rble = proxy_key[11:] if proxy_key.startswith("router_ble:") else ""
    if rble is not None:
        for cand_pid in (proxy_key, short_rble) if short_rble else (proxy_key,):
            if callable(getattr(rble, "room_for", None)):
                explicit_room = str(rble.room_for(cand_pid) or "").strip()
                if explicit_room:
                    return explicit_room
        rhost = ""
        if callable(getattr(rble, "host_for", None)):
            for cand_pid in (proxy_key, short_rble) if short_rble else (proxy_key,):
                rhost = str(rble.host_for(cand_pid) or "").strip()
                if rhost:
                    break
    else:
        rhost = ""
    if dev_reg is None or area_reg is None:
        return ""
    esp = _util.attached_sub(rt, "_esphome", "esphome")
    key_mac = _util.norm_mac_colon(proxy_key)
    want_macs: set[str] = {key_mac} if key_mac else set()
    want_hosts: set[str] = {rhost.lower()} if rhost else set()
    want_names: set[str] = {proxy_key.strip().lower()}
    if short_rble:
        want_names.add(short_rble.strip().lower())
    if esp is not None:
        nodes_map = getattr(esp, "_nodes", None) or {}
        rt_node = nodes_map.get(proxy_key)
        if rt_node is None and key_mac:
            for cand_nid, cand_node in nodes_map.items():
                cspec = getattr(cand_node, "spec", None)
                cdinfo = getattr(cand_node, "device_info", None) or {}
                for raw_m in (
                    cdinfo.get("mac_address"),
                    cdinfo.get("mac"),
                    cdinfo.get("bluetooth_mac_address"),
                    getattr(cspec, "mac", ""),
                ):
                    if raw_m and _util.norm_mac_colon(str(raw_m)) == key_mac:
                        rt_node = cand_node
                        want_names.add(str(cand_nid).strip().lower())
                        break
                if rt_node is not None:
                    break
        spec = getattr(rt_node, "spec", None)
        dinfo = getattr(rt_node, "device_info", None) or {}
        if not dinfo and callable(getattr(esp, "device_info", None)):
            with contextlib.suppress(Exception):
                dinfo = esp.device_info(proxy_key) or {}
        for raw_mac in (
            dinfo.get("mac_address"),
            dinfo.get("mac"),
            dinfo.get("bluetooth_mac_address"),
            getattr(spec, "mac", ""),
        ):
            if raw_mac:
                if nm := _util.norm_mac_colon(str(raw_mac)):
                    want_macs.add(nm)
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

    flat_macs = {m.replace(":", "").lower() for m in want_macs if m}
    if want_macs:
        get_dev = getattr(dev_reg, "async_get_device", None)
        if callable(get_dev):
            for wm in want_macs:
                fm = wm.replace(":", "").lower()
                for ident in (
                    (DOMAIN, f"esphome:{wm.upper()}"),
                    (DOMAIN, f"esphome_{fm}"),
                    (DOMAIN, f"esphome_{wm.lower()}"),
                    ("esphome", fm),
                    ("esphome", wm.lower()),
                    ("esphome", wm.upper()),
                ):
                    d = get_dev(identifiers={ident})
                    if r := _ha_device_room(dev_reg, area_reg, d):
                        return r
                for ckind in ("mac", "bluetooth"):
                    with contextlib.suppress(TypeError):
                        d = get_dev(connections={(ckind, wm.lower())})
                        if r := _ha_device_room(dev_reg, area_reg, d):
                            return r

    want_names_norm = {n.replace("-", "_") for n in want_names}
    for d in _util.iter_device_entries(dev_reg):
        if not getattr(d, "area_id", None):
            continue
        if want_macs:
            for c_kind, c_val in _util.iter_pairs(getattr(d, "connections", ())):
                if str(c_kind) in ("mac", "bluetooth") and _util.norm_mac_colon(str(c_val)) in want_macs:
                    if r := _ha_device_room(dev_reg, area_reg, d):
                        return r
        for _i_dom, i_val in _util.iter_pairs(getattr(d, "identifiers", ())):
            iv = str(i_val or "").strip().lower()
            if iv in want_hosts or any(iv.endswith(fm) for fm in flat_macs):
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
        cands_by_mac = _index_pool_candidates(getattr(rt, "mesh_pool", None), cutoff)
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
    extra = getattr(info, "extra", None)
    pref_home = str(extra.get("home") or "").strip() if isinstance(extra, Mapping) else ""
    xm_room, xm_home = canonicalize_xiaomi_room(
        chosen_room, getattr(rt, "account", None), hass, preferred_home=pref_home
    )
    if not xm_room:
        return None
    return (xm_room, xm_home, chosen_why)


def _esphome_node_aliases(rt: Any, node_id: str) -> tuple[set[str], list[str]]:
    """Return normalized proxy-key aliases and candidate MACs for ESPHome *node_id*."""
    aliases: set[str] = set()
    macs: list[str] = []
    if nk := _norm_proxy_key(node_id):
        aliases.add(nk)
    esp = _util.attached_sub(rt, "_esphome", "esphome")
    if esp is None:
        return aliases, macs
    rt_node = (getattr(esp, "_nodes", None) or {}).get(node_id)
    spec = getattr(rt_node, "spec", None)
    dinfo = dict(getattr(rt_node, "device_info", None) or {})
    if not dinfo and callable(getattr(esp, "device_info", None)):
        with contextlib.suppress(Exception):
            dinfo = dict(esp.device_info(node_id) or {})
    for fld in (
        getattr(spec, "node_id", None),
        getattr(spec, "name", None),
        dinfo.get("name"),
    ):
        if fk := _norm_proxy_key(fld):
            aliases.add(fk)
    for raw_m in (
        dinfo.get("bluetooth_mac_address"),
        dinfo.get("mac_address"),
        dinfo.get("mac"),
        getattr(spec, "mac", None),
    ):
        if nm := _util.norm_mac_colon(str(raw_m or "")):
            aliases.add(nm)
            if nm not in macs:
                macs.append(nm)
    return aliases, macs


def resolve_esphome_proxy_room(
    rt: Any,
    node_id: str,
    *,
    dev_reg: Any = None,
    area_reg: Any = None,
    max_age_s: float = 600.0,
) -> tuple[str, str, str] | None:
    """Infer ``(room_name, home_name, reason)`` for a roomless ESPHome node via BLE proximity."""
    hass = getattr(rt, "hass", None)
    if (dev_reg is None or area_reg is None) and hass is not None:
        with contextlib.suppress(Exception):
            from homeassistant.helpers import area_registry as ar, device_registry as dr

            dev_reg = dev_reg or dr.async_get(hass)
            area_reg = area_reg or ar.async_get(hass)

    alias_keys, node_macs = _esphome_node_aliases(rt, node_id)
    adapters = _iter_adapters(rt)
    cutoff = time.monotonic() - max_age_s
    cands_by_mac = _index_pool_candidates(getattr(rt, "mesh_pool", None), cutoff)
    rble = _util.attached_sub(rt, "_router_ble", "router_ble")
    rble_ids = (
        rble.proxy_ids()
        if rble is not None and callable(getattr(rble, "proxy_ids", None))
        else set()
    )
    best_fwd: tuple[float, str, str] | None = None
    for nmac in node_macs:
        pscores = _collect_proxy_rssi(
            rt,
            nmac,
            f"esphome:{nmac}",
            max_age_s=max_age_s,
            adapters=adapters,
            cands_by_mac=cands_by_mac,
            cutoff=cutoff,
        )
        for pkey, prssi in pscores.items():
            if not pkey or pkey == "local" or _norm_proxy_key(pkey) in alias_keys:
                continue
            proom = _esphome_proxy_room(rt, pkey, dev_reg, area_reg)
            if proom and (best_fwd is None or prssi > best_fwd[0]):
                best_fwd = (prssi, proom, f"fwd@{pkey} ({prssi:.0f} dBm)")

    votes: dict[str, float] = {}
    best_rssi_by_room: dict[str, float] = {}
    peer_count: dict[str, int] = {}
    hub = getattr(rt, "hub", None)
    devices = (getattr(hub, "devices", None) or {}).values()
    for peer in devices:
        pdid = str(getattr(peer, "did", "") or "")
        if not pdid or not is_ble_or_mesh_device(peer):
            continue
        proom = _device_room_by_did(rt, dev_reg, area_reg, pdid, peer)
        if not proom:
            continue
        pmac = str(getattr(peer, "mac", "") or "")
        pscores = _collect_proxy_rssi(
            rt,
            pmac,
            pdid,
            max_age_s=max_age_s,
            adapters=adapters,
            cands_by_mac=cands_by_mac,
            cutoff=cutoff,
        )
        if not pscores:
            continue
        my_rssi = max(
            (v for k, v in pscores.items() if _norm_proxy_key(k) in alias_keys),
            default=None,
        )
        if my_rssi is None or my_rssi < _PROXY_MIN_VOTE_RSSI:
            continue
        other_esp = [
            v
            for k, v in pscores.items()
            if _norm_proxy_key(k) not in alias_keys
            and k != "local"
            and k not in rble_ids
            and not str(k).startswith("router_ble:")
        ]
        weight = 10.0 ** ((my_rssi + 90.0) / 15.0)
        if not other_esp or my_rssi >= max(other_esp) - 1.5:
            weight *= 2.5
        elif max(other_esp) - my_rssi >= 8.0:
            weight *= 0.2
        votes[proom] = votes.get(proom, 0.0) + weight
        peer_count[proom] = peer_count.get(proom, 0) + 1
        if proom not in best_rssi_by_room or my_rssi > best_rssi_by_room[proom]:
            best_rssi_by_room[proom] = my_rssi

    chosen_room = ""
    chosen_why = ""
    if votes:
        ranked = sorted(votes.items(), key=lambda kv: kv[1], reverse=True)
        top_room, top_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) > 1 else 0.0
        top_best = best_rssi_by_room[top_room]
        if (
            top_best >= -72.0
            or (len(ranked) == 1 and top_best >= -84.0)
            or (second_score > 0.0 and top_score >= second_score * 1.2 and top_best >= -82.0)
        ):
            chosen_room = top_room
            chosen_why = f"ble_peers:{peer_count[top_room]} (best {top_best:.0f} dBm)"

    if best_fwd is not None and (not chosen_room or best_fwd[0] >= best_rssi_by_room.get(chosen_room, -999.0) + 6.0):
        chosen_room, chosen_why = best_fwd[1], best_fwd[2]

    if not chosen_room:
        return None
    xm_room, xm_home = canonicalize_xiaomi_room(chosen_room, getattr(rt, "account", None), hass)
    if not xm_room:
        return (chosen_room, "", chosen_why)
    return (xm_room, xm_home, chosen_why)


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
