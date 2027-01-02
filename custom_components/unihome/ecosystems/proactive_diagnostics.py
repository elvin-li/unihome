"""Proactive home diagnostics powered by Rust smarthome-core native primitives."""
from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Mapping
from typing import Any

from unihome.core.native import get_native_core
from unihome.core.values import safe_float

_CONSUMABLE_TOKENS = (
    "filter",
    "consumable",
    "brush",
    "mop",
    "cartridge",
    "ro_",
    "ppc",
    "滤芯",
    "滤网",
    "耗材",
    "边刷",
    "主刷",
    "拖布",
)
_HIGH_POWER_APPLIANCE_HINTS = (
    "water_heater",
    "dishwasher",
    "washer",
    "dryer",
    "ev_charger",
    "热水器",
    "洗碗机",
    "洗衣机",
    "烘干机",
    "充电桩",
)
_DEFAULT_TARIFF_JSON = json.dumps({
    "tier_limits": [230.0, 400.0],
    "tier_prices": [0.56, 0.61, 0.86],
    "valley_adj": -0.24,
    "flat_adj": 0.0,
    "peak_adj": 0.29,
    "tip_adj": 0.40,
})


def _eval_coin_cell(
    nc: Any,
    pct: int,
    mv: int | None,
    ambient_temp_c: float | None,
) -> dict[str, Any]:
    fn = getattr(nc, "evaluate_coin_cell_health_py", None) if nc is not None else None
    if callable(fn):
        try:
            res = fn(
                max(0, min(100, int(pct))),
                int(mv) if mv is not None and mv > 0 else None,
                float(ambient_temp_c) if ambient_temp_c is not None else None,
                None,
            )
            if isinstance(res, Mapping):
                st = str(res.get("status") or "healthy")
                return {
                    "status": st,
                    "cold_sag_compensated": st == "cold_sag",
                    "needs_replacement": st == "replace_now",
                    "effective_pct": res.get("compensated_pct", pct),
                }
        except Exception:
            pass
    cold_sag = bool(
        ambient_temp_c is not None
        and ambient_temp_c <= 5.0
        and ((mv is not None and 2550 <= mv <= 2820) or (10 <= pct <= 35))
    )
    crit = (mv is not None and mv < 2550) or pct <= 10
    warn = (mv is not None and mv < 2700) or pct <= 25
    status = "cold_sag" if cold_sag else ("replace_now" if crit else ("low_soon" if warn else "healthy"))
    return {
        "status": status,
        "cold_sag_compensated": cold_sag,
        "needs_replacement": bool(crit and not cold_sag),
        "effective_pct": pct,
    }


def _eval_consumable(
    nc: Any, remaining_pct: float | None, remaining_days: float | None, label: str
) -> dict[str, Any]:
    fn = getattr(nc, "evaluate_consumable_life_py", None) if nc is not None else None
    if callable(fn):
        try:
            if remaining_pct is not None:
                res = fn(max(0.0, 100.0 - float(remaining_pct)) * 3.0, 300.0, float(remaining_pct))
            elif remaining_days is not None:
                used_h = max(0.0, (180.0 - float(remaining_days)) * 24.0)
                res = fn(used_h, 180.0 * 24.0, None)
            else:
                res = None
            if isinstance(res, Mapping):
                lvl = str(res.get("level") or "normal")
                return {
                    "label": label,
                    "status": lvl,
                    "needs_attention": lvl != "normal",
                    "remaining_pct": remaining_pct if remaining_pct is not None else res.get("remaining_pct"),
                    "remaining_days": remaining_days,
                }
        except Exception:
            pass
    expired = (remaining_pct is not None and remaining_pct <= 0) or (
        remaining_days is not None and remaining_days <= 0
    )
    soon = (remaining_pct is not None and remaining_pct <= 15) or (
        remaining_days is not None and remaining_days <= 21
    )
    status = "expired" if expired else ("replace_soon" if soon else "normal")
    return {
        "label": label,
        "status": status,
        "needs_attention": status != "normal",
        "remaining_pct": remaining_pct,
        "remaining_days": remaining_days,
    }


def _eval_valley_window(
    nc: Any, duration_hours: int, power_kw: float, current_hour: int | None = None
) -> dict[str, Any]:
    hrs = max(1, min(8, int(duration_hours)))
    kwh = max(0.1, float(power_kw)) * hrs
    cur_h = dt.datetime.now().hour if current_hour is None else (int(current_hour) % 24)
    fn = getattr(nc, "recommend_valley_window_py", None) if nc is not None else None
    if callable(fn):
        try:
            res = fn(_DEFAULT_TARIFF_JSON, 1, cur_h, hrs, None)
            if isinstance(res, Mapping):
                sh = int(res.get("recommended_start_hour", 0))
                imm = float(res.get("immediate_avg_price", 0.85))
                avg = float(res.get("avg_unit_price", 0.32))
                saving = round(max(0.0, (imm - avg) * kwh), 2)
                return {
                    "start_hour": sh,
                    "end_hour": (sh + hrs) % 24,
                    "duration_hours": hrs,
                    "estimated_kwh": round(kwh, 2),
                    "estimated_saving_cny": saving,
                }
        except Exception:
            pass
    return {
        "start_hour": 0,
        "end_hour": hrs % 24,
        "duration_hours": hrs,
        "estimated_kwh": round(kwh, 2),
        "estimated_saving_cny": round(0.53 * kwh, 2),
    }


async def async_collect_proactive_diagnostics(
    hass: Any,
    rt: Any,
    *,
    ambient_temp_c: float | None = None,
) -> dict[str, Any]:
    """Scan active HA states, BLE/Mesh health, consumables, TOU appliances, and HomeKit shards."""
    nc = get_native_core()
    states_obj = getattr(hass, "states", None)
    all_states = list(states_obj.async_all()) if callable(getattr(states_obj, "async_all", None)) else []

    if ambient_temp_c is None:
        temps: list[float] = []
        for st in all_states:
            attrs = getattr(st, "attributes", None) or {}
            if attrs.get("device_class") == "temperature" and attrs.get("unit_of_measurement") in ("°C", "celsius"):
                val = safe_float(getattr(st, "state", None))
                if val is not None and -35.0 <= val <= 50.0:
                    temps.append(val)
        if temps:
            ambient_temp_c = round(min(temps), 1)

    battery_alerts: list[dict[str, Any]] = []
    consumable_alerts: list[dict[str, Any]] = []
    tou_recommendations: list[dict[str, Any]] = []
    seen_tou_targets: set[str] = set()

    for st in all_states:
        eid = str(getattr(st, "entity_id", "") or "")
        domain, _, _ = eid.partition(".")
        attrs = getattr(st, "attributes", None) or {}
        fname = str(attrs.get("friendly_name") or eid)
        dc = str(attrs.get("device_class") or "").lower()
        unit = str(attrs.get("unit_of_measurement") or "")
        raw_val = safe_float(getattr(st, "state", None))

        if domain == "sensor" and dc == "battery" and raw_val is not None and 0.0 <= raw_val <= 100.0:
            pct = int(round(raw_val))
            _vmv = attrs.get("voltage_mv")
            mv_raw = safe_float(_vmv if _vmv is not None else attrs.get("battery_voltage_mv"))
            mv = int(round(mv_raw)) if mv_raw is not None else None
            diag = _eval_coin_cell(nc, pct, mv, ambient_temp_c)
            st_code = str(diag.get("status") or "healthy")
            if st_code != "healthy" or pct <= 25:
                battery_alerts.append({
                    "entity_id": eid,
                    "name": fname,
                    "battery_pct": pct,
                    "voltage_mv": mv,
                    "ambient_temp_c": ambient_temp_c,
                    "status": st_code,
                    "cold_sag_compensated": bool(diag.get("cold_sag_compensated")),
                    "needs_replacement": bool(diag.get("needs_replacement")),
                })

        low_key = f"{eid} {fname}".lower()
        if domain == "sensor" and raw_val is not None and any(tok in low_key for tok in _CONSUMABLE_TOKENS):
            rem_pct = raw_val if unit == "%" and 0.0 <= raw_val <= 100.0 else None
            rem_days = raw_val if unit in ("d", "days", "天") and raw_val >= 0.0 else None
            if rem_pct is not None or rem_days is not None:
                cdiag = _eval_consumable(nc, rem_pct, rem_days, fname)
                if cdiag.get("needs_attention"):
                    consumable_alerts.append({
                        "entity_id": eid,
                        "name": fname,
                        "status": str(cdiag.get("status") or "replace_soon"),
                        "remaining_pct": rem_pct,
                        "remaining_days": rem_days,
                    })

        if domain in ("water_heater", "switch", "select") and any(h in low_key for h in _HIGH_POWER_APPLIANCE_HINTS):
            if len(tou_recommendations) < 6 and eid not in seen_tou_targets:
                seen_tou_targets.add(eid)
                p_kw = 2.0 if domain == "water_heater" or "热水器" in fname else 1.6
                dur_h = 2 if domain == "water_heater" else 1
                win = _eval_valley_window(nc, dur_h, p_kw, current_hour=19)
                tou_recommendations.append({
                    "entity_id": eid,
                    "name": fname,
                    "recommended_window": f"{int(win.get('start_hour', 0)):02d}:00–{int(win.get('end_hour', 2)):02d}:00",
                    "estimated_kwh": win.get("estimated_kwh", round(p_kw * dur_h, 2)),
                    "estimated_saving_cny": win.get("estimated_saving_cny", 0.0),
                })

    blindspots: list[dict[str, Any]] = []
    hub = getattr(rt, "hub", None)
    hub_devs = dict(getattr(hub, "devices", None) or {})
    io_hub = getattr(rt, "io_hub", None)
    rssi_map: dict[str, Any] = {}
    if io_hub is not None and callable(getattr(io_hub, "rssi_snapshot", None)):
        try:
            for row in io_hub.rssi_snapshot() or ():
                if isinstance(row, Mapping) and row.get("mac"):
                    rssi_map[str(row["mac"]).upper()] = row
        except Exception:
            pass
    for did, info in hub_devs.items():
        proto = str(getattr(info, "protocol", "") or "").lower()
        if proto not in ("ble", "mesh") and not str(did).startswith("blt."):
            continue
        extra = getattr(info, "extra", None) or {}
        mac = str(getattr(info, "mac", None) or extra.get("mac") or "").upper()
        rssi_row = rssi_map.get(mac) or {}
        rssi = safe_float(rssi_row.get("rssi") if rssi_row else extra.get("rssi"))
        _pc = rssi_row.get("proxy_count")
        if _pc is None:
            _pc = extra.get("proxy_count")
        if _pc is None or isinstance(_pc, bool):
            proxy_cnt = 1
        else:
            try:
                proxy_cnt = int(_pc)
            except (TypeError, ValueError, OverflowError):
                proxy_cnt = 1
        if rssi is not None and rssi <= -82.0 and proxy_cnt <= 1:
            blindspots.append({
                "did": str(did),
                "name": str(getattr(info, "name", "") or did),
                "model": str(getattr(info, "model", "") or ""),
                "rssi": int(round(rssi)),
                "proxy_count": proxy_cnt,
                "single_point_risk": True,
            })

    hap_capacity: dict[str, Any] = {
        "max_per_bridge": 150,
        "bridged_limit": 149,
        "accessory_count": 0,
        "needs_sharding": False,
        "recommended_shards": 1,
    }
    sc = getattr(rt, "smartcore", None)
    hap = getattr(sc, "hap", None) if sc is not None else None
    if hap is not None and callable(getattr(hap, "status", None)):
        try:
            try:
                hst = hap.status(include_qr=False)
            except TypeError:
                hst = hap.status()
            shard_sum = hst.get("shard_summary") or {}
            metrics = hst.get("metrics") or {}
            shard_total = shard_sum.get("total_accessories")
            if shard_total is None and (
                "primary_entities" in shard_sum or "sub_bridge_entities" in shard_sum
            ):
                shard_total = int(shard_sum.get("primary_entities") or 0) + int(
                    shard_sum.get("sub_bridge_entities") or 0
                )
            acc_cnt = int(shard_total or metrics.get("accessory_count") or 0)
            rec_shards = max(1, (max(0, acc_cnt) + 148) // 149) if acc_cnt > 0 else 1
            hap_capacity.update({
                "running": bool(hst.get("running")),
                "bridge_name": str(hst.get("bridge_name") or "UniHome SmartCore Bridge"),
                "accessory_count": acc_cnt,
                "needs_sharding": acc_cnt > 149,
                "recommended_shards": rec_shards,
                "room_bridges_enabled": bool(hst.get("room_bridges_enabled")),
            })
        except Exception:
            pass

    return {
        "ok": True,
        "generated_at": int(time.time()),
        "native_accel": nc is not None,
        "ambient_temp_c": ambient_temp_c,
        "counts": {
            "battery_alerts": len(battery_alerts),
            "blindspots": len(blindspots),
            "consumable_alerts": len(consumable_alerts),
            "tou_recommendations": len(tou_recommendations),
        },
        "battery_alerts": battery_alerts[:25],
        "blindspots": blindspots[:25],
        "consumable_alerts": consumable_alerts[:25],
        "tou_recommendations": tou_recommendations,
        "hap_capacity": hap_capacity,
    }
