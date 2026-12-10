"""Device and entity matching between source integrations and UniHome."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .migrate_model import (
    _ATTR_CANON,
    _canon_attr,
    DeviceSnapshot,
    EntitySnapshot,
    is_parked_backup_entity_id,
    _NON_ALNUM_RE,
    normalize_mac,
    _normalize_text,
    TARGET_DOMAIN,
)


# Source unique_id patterns
_XH_PROP_RE = re.compile(r"(?:^|_)p_(\d+)_(\d+)(?:$|_)")
_XH_ACT_RE = re.compile(r"(?:^|_)a_(\d+)_(\d+)(?:$|_)")
_XH_EVT_RE = re.compile(r"(?:^|_)e_(\d+)_(\d+)(?:$|_)")
_XH_SVC_RE = re.compile(r"(?:^|_)s_(\d+)(?:$|_)")

_MIOT_SIID_PROP_PIID_RE = re.compile(r"^([A-Za-z0-9_.:]+)-(\d+)\.([A-Za-z0-9_.-]+)-(\d+)$")
_MIOT_SIID_PIID_RE = re.compile(r"^([A-Za-z0-9_.:]+)-(\d+)-(\d+)$")
_MIOT_SIID_SVC_RE = re.compile(r"^([A-Za-z0-9_.:]+)-(\d+)(?:\.([A-Za-z0-9_.-]+))?$")
_MIOT_ATTR_RE = re.compile(r"^([A-Za-z0-9_.:]+)-([A-Za-z][A-Za-z0-9_.-]*)$")

_BLE_MAC_PREFIX_RE = re.compile(
    r"^([0-9A-Fa-f]{2}(?:[:-]?[0-9A-Fa-f]{2}){5})[_-]([A-Za-z0-9_.-]+)$"
)
_GENERIC_PREFIX_ATTR_RE = re.compile(r"^([A-Za-z0-9_.:]+?)[_-]([A-Za-z][A-Za-z0-9_.-]*)$")

# UniHome unique_id key patterns (after "<did>_")
_UH_KEY_PROP_RE = re.compile(r"^([a-z_]+)_(\d+)_(\d+)$")
_UH_KEY_SVC_RE = re.compile(r"^([a-z_]+)_(\d+)$")


def _add_did_token(token: str, dids: set[str], ble_ids: set[str]) -> None:
    if re.fullmatch(r"\d{4,22}", token) or token.startswith(("blt.", "lumi.", "ir.", "group.")):
        dids.add(token)
        if token.startswith("blt."):
            ble_ids.add(token)


def _record_mac(raw: str | None, macs: set[str], ble_ids: set[str], *, as_ble: bool = True) -> str | None:
    nm = normalize_mac(raw)
    if nm:
        macs.add(nm)
        if as_ble:
            ble_ids.add(nm)
    return nm


def _extract_dids_from_token(token: str) -> tuple[set[str], set[str], set[str]]:
    """Extract (dids, ble_ids, macs) from one identifier string."""
    dids: set[str] = set()
    ble_ids: set[str] = set()
    macs: set[str] = set()
    raw = str(token or "").strip()
    if not raw:
        return dids, ble_ids, macs

    _record_mac(raw, macs, ble_ids)

    # Strip @region suffix if present
    base = raw.split("@", 1)[0]
    for candidate in (raw, base):
        candidate = candidate.removeprefix("did:")
        if candidate.startswith("blt."):
            ble_ids.add(candidate)
            dids.add(candidate)
        elif candidate.startswith("lumi."):
            dids.add(candidate.lower())
            ieee = candidate[5:].lower().lstrip("0x")
            if ieee:
                dids.add(ieee)
        elif candidate.startswith("0x") and len(candidate) >= 10:
            hex_part = candidate[2:].lower()
            dids.add(hex_part)
            dids.add(f"lumi.{hex_part}")
        elif re.fullmatch(r"\d{4,22}", candidate):
            dids.add(candidate)
        elif "_" in candidate:
            # e.g. <uid>_<did> in xiaomi_home
            _add_did_token(candidate.rsplit("_", 1)[-1], dids, ble_ids)
        elif "-" in candidate:
            # e.g. <mac_no_colon>-<did> in xiaomi_miot
            left, right = candidate.split("-", 1)
            _record_mac(left, macs, ble_ids)
            _add_did_token(right, dids, ble_ids)
            _record_mac(right, macs, ble_ids)
        elif candidate not in macs:
            # Keep opaque did if non-empty and not purely punctuation
            dids.add(candidate)
    return dids, ble_ids, macs


def extract_device_keys(dev: DeviceSnapshot) -> dict[str, Any]:
    """Build normalized matching keys for a device snapshot."""
    dids: set[str] = set(dev.extra_dids)
    ble_ids: set[str] = set()
    macs: set[str] = set()

    for m in dev.extra_macs:
        _record_mac(m, macs, ble_ids)

    for _dom, val in dev.identifiers:
        d, b, m = _extract_dids_from_token(val)
        dids.update(d)
        ble_ids.update(b)
        macs.update(m)

    for ctype, cval in dev.connections:
        low_type = str(ctype).lower()
        if _record_mac(cval, macs, ble_ids, as_ble=(low_type in ("bluetooth", "ble"))):
            continue
        if low_type == "zigbee":
            cleaned = str(cval).strip().lower().removeprefix("0x")
            if cleaned:
                dids.add(cleaned)
                dids.add(f"lumi.{cleaned}")

    for d in list(dids):
        if d.startswith("blt."):
            ble_ids.add(d)

    return {
        "dids": dids,
        "ble_ids": ble_ids,
        "macs": macs,
        "model": (dev.model or "").strip().lower(),
        "name": _normalize_text(dev.name_by_user or dev.name),
    }


def match_devices(
    source_devices: Sequence[DeviceSnapshot],
    target_devices: Sequence[DeviceSnapshot],
) -> tuple[dict[str, tuple[DeviceSnapshot, str, float]], list[DeviceSnapshot]]:
    """Match source devices to UniHome target devices.

    Returns ``({source_dev_id: (target_dev, match_by, confidence)}, unmatched_source_devices)``.
    """
    tgt_keys = {d.id: extract_device_keys(d) for d in target_devices}
    by_did: dict[str, list[DeviceSnapshot]] = {}
    by_ble: dict[str, list[DeviceSnapshot]] = {}
    by_mac: dict[str, list[DeviceSnapshot]] = {}
    by_model_name: dict[tuple[str, str], list[DeviceSnapshot]] = {}
    key_indices = (("dids", by_did, "did", 1.0), ("ble_ids", by_ble, "ble_id", 0.98), ("macs", by_mac, "mac", 0.95))

    for td in target_devices:
        k = tgt_keys[td.id]
        for field_name, idx_map, _, _ in key_indices:
            for item in k[field_name]:
                idx_map.setdefault(item, []).append(td)
        if k["model"] and k["name"]:
            by_model_name.setdefault((k["model"], k["name"]), []).append(td)

    matched: dict[str, tuple[DeviceSnapshot, str, float]] = {}
    unmatched: list[DeviceSnapshot] = []

    for sd in source_devices:
        sk = extract_device_keys(sd)
        hit: tuple[DeviceSnapshot, str, float] | None = None
        for field_name, idx_map, label, conf in key_indices:
            for key in sorted(sk[field_name]):
                cands = idx_map.get(key)
                if cands:
                    hit = (cands[0], label, conf)
                    break
            if hit is not None:
                break
        if hit is None and sk["model"] and sk["name"]:
            cands = by_model_name.get((sk["model"], sk["name"]))
            if cands and len(cands) == 1:
                hit = (cands[0], "model_name", 0.75)

        if hit is not None:
            matched[sd.id] = hit
        else:
            unmatched.append(sd)

    return matched, unmatched


def parse_source_unique_id(platform: str, unique_id: str, entity_domain: str = "") -> dict[str, Any]:
    """Parse a source integration entity ``unique_id`` into normalized matching hints."""
    uid = str(unique_id or "").strip()
    plat = str(platform or "").strip().lower()
    info: dict[str, Any] = {
        "platform": plat,
        "raw": uid,
        "kind": "unknown",
        "siid": None,
        "piid": None,
        "aiid": None,
        "eiid": None,
        "attr": "",
        "did_or_mac": "",
    }
    if not uid:
        return info

    if plat == "xiaomi_home":
        if m := _XH_PROP_RE.search(uid):
            info.update(kind="prop", siid=int(m.group(1)), piid=int(m.group(2)))
        elif m := _XH_ACT_RE.search(uid):
            info.update(kind="action", siid=int(m.group(1)), aiid=int(m.group(2)))
        elif m := _XH_EVT_RE.search(uid):
            info.update(kind="event", siid=int(m.group(1)), eiid=int(m.group(2)))
        elif m := _XH_SVC_RE.search(uid):
            info.update(kind="service", siid=int(m.group(1)))
        # Extract embedded numeric / blt device tag if present
        tag_m = re.search(r"(?:^|[._])(blt\.[A-Za-z0-9.]+|\d{5,22})(?:_|$)", uid)
        if tag_m:
            info["did_or_mac"] = tag_m.group(1)
        return info

    if plat == "xiaomi_miot":
        if m := _MIOT_SIID_PROP_PIID_RE.match(uid):
            info.update(
                kind="prop",
                did_or_mac=m.group(1),
                siid=int(m.group(2)),
                attr=_canon_attr(m.group(3)),
                piid=int(m.group(4)),
            )
        elif m := _MIOT_SIID_PIID_RE.match(uid):
            info.update(kind="prop", did_or_mac=m.group(1), siid=int(m.group(2)), piid=int(m.group(3)))
        elif m := _MIOT_SIID_SVC_RE.match(uid):
            info.update(
                kind="service",
                did_or_mac=m.group(1),
                siid=int(m.group(2)),
                attr=_canon_attr(m.group(3) or entity_domain),
            )
        elif m := _MIOT_ATTR_RE.match(uid):
            info.update(kind="attr", did_or_mac=m.group(1), attr=_canon_attr(m.group(2)))
        return info

    if plat in ("xiaomi_miio", "aqara_gateway", "xiaomi_gateway3", "xiaomi_ble"):
        if m := _BLE_MAC_PREFIX_RE.match(uid):
            info.update(
                kind="attr",
                did_or_mac=normalize_mac(m.group(1)) or m.group(1),
                attr=_canon_attr(m.group(2)),
            )
        elif plat != "xiaomi_ble" and (m := _GENERIC_PREFIX_ATTR_RE.match(uid)):
            left, right = m.group(1), m.group(2)
            right_norm = _NON_ALNUM_RE.sub("_", right.lower()).strip("_")
            # If "<domain>_<mac_or_did>", treat as primary entity
            if left.lower() in ("light", "switch", "fan", "vacuum", "climate", "cover", "lock", "humidifier", "remote"):
                info.update(kind="primary", did_or_mac=right, attr=_canon_attr(left))
            elif right_norm in _ATTR_CANON or re.fullmatch(r"(?:channel|switch|button|relay|outlet)_\d+", right_norm):
                info.update(kind="attr", did_or_mac=left, attr=_canon_attr(right))
            else:
                info.update(kind="primary", did_or_mac=uid, attr=_canon_attr(entity_domain))
        elif plat != "xiaomi_ble":
            info.update(kind="primary", did_or_mac=uid, attr=_canon_attr(entity_domain))
        return info

    return info


def parse_unihome_unique_id(entity: EntitySnapshot) -> dict[str, Any]:
    """Parse UniHome ``<did>_<desc.key>`` unique_id into structured matching metadata."""
    uid = entity.unique_id
    did = ""
    key = uid
    if "_" in uid:
        did, key = uid.split("_", 1)
    parsed: dict[str, Any] = {
        "did": did,
        "key": key,
        "kind": "unknown",
        "siid": entity.siid,
        "piid": None,
        "aiid": None,
        "eiid": None,
        "attr": _canon_attr(entity.device_class or entity.original_device_class or ""),
    }
    if key == "ir_remote":
        parsed["kind"] = "ir_remote"
        parsed["attr"] = "ir_remote"
    elif key == "spec_missing" or key.startswith("link_"):
        parsed["kind"] = "diagnostic"
    elif m := _UH_KEY_PROP_RE.match(key):
        plat_tag, s, idx = m.group(1), int(m.group(2)), int(m.group(3))
        parsed["siid"] = s
        if plat_tag in ("button", "notify"):
            parsed.update(kind="action", aiid=idx)
        elif plat_tag == "event":
            parsed.update(kind="event", eiid=idx)
        else:
            parsed.update(kind="prop", piid=idx)
    elif m := _UH_KEY_SVC_RE.match(key):
        parsed.update(kind="service", siid=int(m.group(2)), attr=_canon_attr(m.group(1)))
    return parsed


def _score_entity_pair(
    src: EntitySnapshot,
    src_parsed: dict[str, Any],
    tgt: EntitySnapshot,
    tgt_parsed: dict[str, Any],
) -> tuple[float, str] | None:
    """Return ``(score, reason)`` if ``src`` and ``tgt`` are a plausible match, else ``None``."""
    if tgt_parsed["kind"] == "diagnostic":
        return None
    same_domain = src.domain == tgt.domain
    sk = src_parsed["kind"]
    tk = tgt_parsed["kind"]

    # 1. Exact (siid, piid) match
    if sk == "prop" and src_parsed["siid"] is not None and src_parsed["piid"] is not None:
        ref = (src_parsed["siid"], src_parsed["piid"])
        if tk == "prop" and tgt_parsed["siid"] == ref[0] and tgt_parsed["piid"] == ref[1]:
            return (100.0 if same_domain else 60.0, "exact_siid_piid")
        if ref in tgt.claimed_props:
            return (96.0 if same_domain else 58.0, "claimed_primary_prop")
        # If target is a primary service entity on the same siid (e.g. light_2 for _p_2_1)
        if tk == "service" and tgt_parsed["siid"] == ref[0]:
            if same_domain:
                return (90.0, "service_siid_match")
            return (54.0, "cross_domain_service_siid")

    # 2. / 3. Exact (siid, aiid) or (siid, eiid) match
    for kind, iid, claimed in (
        ("action", "aiid", tgt.claimed_actions),
        ("event", "eiid", tgt.claimed_events),
    ):
        if sk == kind and src_parsed["siid"] is not None and src_parsed[iid] is not None:
            ref = (src_parsed["siid"], src_parsed[iid])
            if tk == kind and tgt_parsed["siid"] == ref[0] and tgt_parsed[iid] == ref[1]:
                return (100.0 if same_domain else 60.0, f"exact_siid_{iid}")
            if ref in claimed:
                return (94.0 if same_domain else 56.0, f"claimed_{kind}")

    # 4. Service-level match (e.g. xiaomi_home _s_2 or xiaomi_miot <did>-2)
    if sk == "service" and src_parsed["siid"] is not None and tgt_parsed["siid"] == src_parsed["siid"]:
        if tk == "service":
            return (98.0 if same_domain else 55.0, "exact_siid_service")
        if same_domain:
            return (85.0, "siid_domain_match")

    # 5. Primary single-domain match (e.g. xiaomi_miio single light/vacuum/remote)
    if sk == "primary" and same_domain:
        if tk in ("service", "ir_remote"):
            return (88.0, "primary_domain_match")
        return (72.0, "same_domain_fallback")

    # 6. Attribute / device_class / name semantic match
    s_attr = src_parsed.get("attr") or _canon_attr(src.device_class or src.original_device_class)
    t_attr = tgt_parsed.get("attr") or _canon_attr(tgt.device_class or tgt.original_device_class)
    if s_attr and t_attr and s_attr == t_attr:
        return (84.0 if same_domain else 48.0, f"attr:{s_attr}")

    s_name = _normalize_text(src.name or src.original_name or src.entity_id.split(".", 1)[-1])
    t_name = _normalize_text(tgt.name or tgt.original_name or tgt.entity_id.split(".", 1)[-1])
    if s_attr and t_name and s_attr.replace("_", " ") in t_name:
        return (78.0 if same_domain else 44.0, f"name_attr:{s_attr}")
    if s_name and t_name and s_name == t_name and same_domain:
        return (76.0, "exact_name_match")

    return None


def _match_entities_for_devices(
    source_entities: Sequence[EntitySnapshot],
    target_entities: Sequence[EntitySnapshot],
    device_matches: Mapping[str, tuple[DeviceSnapshot, str, float]],
    target_devices_by_id: Mapping[str, DeviceSnapshot],
    *,
    sources: Sequence[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Match source entities to target UniHome entities.

    Returns ``(exact_same_domain, cross_domain, unmatched)``.
    """
    target_by_dev: dict[str, list[EntitySnapshot]] = {}
    target_by_did: dict[str, list[EntitySnapshot]] = {}
    tgt_parsed_map: dict[str, dict[str, Any]] = {}
    for te in target_entities:
        tp = parse_unihome_unique_id(te)
        tgt_parsed_map[te.entity_id] = tp
        if te.device_id:
            target_by_dev.setdefault(te.device_id, []).append(te)
        if tp["did"]:
            target_by_did.setdefault(tp["did"], []).append(te)

    # Also resolve target device DIDs -> target entities
    dev_to_targets: dict[str, list[EntitySnapshot]] = {}
    for td_id, td in target_devices_by_id.items():
        pool: list[EntitySnapshot] = list(target_by_dev.get(td_id, []))
        seen_eids = {e.entity_id for e in pool}
        for dom, val in td.identifiers:
            if dom == TARGET_DOMAIN:
                for te in target_by_did.get(val, []):
                    if te.entity_id not in seen_eids:
                        pool.append(te)
                        seen_eids.add(te.entity_id)
        dev_to_targets[td_id] = pool

    # Pre-index target devices by TARGET_DOMAIN did and normalized MAC for O(M + D) fallback lookup.
    td_by_did: dict[str, DeviceSnapshot] = {}
    td_by_mac: dict[str, DeviceSnapshot] = {}
    for td in target_devices_by_id.values():
        for dom, val in td.identifiers:
            if dom == TARGET_DOMAIN and val not in td_by_did:
                td_by_did[val] = td
        for mac in extract_device_keys(td)["macs"]:
            td_by_mac.setdefault(mac, td)

    # Score all candidate pairs
    candidates: list[tuple[float, EntitySnapshot, EntitySnapshot, str, DeviceSnapshot, str]] = []
    no_device_sources: list[EntitySnapshot] = []
    device_matched_sources: list[tuple[EntitySnapshot, DeviceSnapshot, str]] = []

    for se in source_entities:
        dm = device_matches.get(se.device_id or "")
        sp: dict[str, Any] | None = None
        if dm is None:
            # Fallback: try matching by did_or_mac embedded in unique_id
            sp = parse_source_unique_id(se.platform, se.unique_id, se.domain)
            hint = sp.get("did_or_mac") or ""
            hint_mac = normalize_mac(hint)
            matched_td: DeviceSnapshot | None = None
            matched_by = ""
            if hint and hint in target_by_did:
                matched_td = td_by_did.get(hint)
                if matched_td is not None:
                    matched_by = "unique_id_did"
            elif hint_mac:
                matched_td = td_by_mac.get(hint_mac)
                if matched_td is not None:
                    matched_by = "unique_id_mac"
            if matched_td is None:
                no_device_sources.append(se)
                continue
            td, match_by = matched_td, matched_by
        else:
            td, match_by, _ = dm

        device_matched_sources.append((se, td, match_by))
        if sp is None:
            sp = parse_source_unique_id(se.platform, se.unique_id, se.domain)
        pool = dev_to_targets.get(td.id, [])
        for te in pool:
            res = _score_entity_pair(se, sp, te, tgt_parsed_map[te.entity_id])
            if res is not None:
                score, reason = res
                candidates.append((score, se, te, reason, td, match_by))

    # Greedy 1-to-1 assignment by highest score
    candidates.sort(key=lambda item: (-item[0], item[1].entity_id, item[2].entity_id))
    used_src: set[str] = set()
    used_tgt: set[str] = set()
    matches: list[dict[str, Any]] = []
    cross_domain: list[dict[str, Any]] = []

    for score, se, te, reason, td, dev_match_by in candidates:
        if se.entity_id in used_src or te.entity_id in used_tgt:
            continue
        used_src.add(se.entity_id)
        used_tgt.add(te.entity_id)
        if is_parked_backup_entity_id(se.entity_id):
            continue
        same_domain = se.domain == te.domain
        record = {
            "source_entity_id": se.entity_id,
            "source_unique_id": se.unique_id,
            "source_registry_id": se.registry_id,
            "source_platform": se.platform,
            "source_domain": se.domain,
            "source_device_id": se.device_id,
            "source_config_entry_id": se.config_entry_id,
            "target_entity_id": te.entity_id,
            "target_unique_id": te.unique_id,
            "target_registry_id": te.registry_id,
            "target_domain": te.domain,
            "target_device_id": te.device_id or td.id,
            "target_config_entry_id": te.config_entry_id,
            "sources": list(sources) if sources is not None else [],
            "match_type": "exact" if same_domain and score >= 85.0 else ("heuristic" if same_domain else "cross_domain"),
            "match_reason": reason,
            "device_match_by": dev_match_by,
            "score": round(score, 2),
            "can_preserve_entity_id": same_domain,
        }
        if same_domain:
            matches.append(record)
        else:
            record["warning"] = (
                f"Cross-domain match ({se.domain} -> {te.domain}): Home Assistant cannot "
                f"rename {se.entity_id} to {te.entity_id}; manual update or customizes override needed."
            )
            cross_domain.append(record)

    def _unmatched_item(se_item: EntitySnapshot, reason_code: str, target_dev: str | None = None) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "entity_id": se_item.entity_id,
            "unique_id": se_item.unique_id,
            "platform": se_item.platform,
            "domain": se_item.domain,
            "device_id": se_item.device_id,
            "reason": reason_code,
        }
        if target_dev is not None:
            rec["target_device_id"] = target_dev
        return rec

    unmatched = [
        _unmatched_item(se, "device_not_matched")
        for se in no_device_sources
        if not is_parked_backup_entity_id(se.entity_id)
    ]
    unmatched.extend(
        _unmatched_item(se, "no_target_entity_match", td.id)
        for se, td, _ in device_matched_sources
        if se.entity_id not in used_src and not is_parked_backup_entity_id(se.entity_id)
    )

    return matches, cross_domain, unmatched
