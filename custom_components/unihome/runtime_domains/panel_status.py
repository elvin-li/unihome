"""Panel WebSocket push, latency/health sampling, status/device payloads, and route pins."""
from __future__ import annotations



import collections
import contextlib
import math
from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.core import callback

from ..const import DEFAULT_FEATURES, PUSH_COALESCE_S, hidden_tabs_from_options
from ..core import badge as bdg
from ..core import stack_adapter as sa
from . import _base


def _pos_finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) and f > 0.0 else None


class PanelStatusMixin:
    def _flush_shared_logs(self) -> None:
        self._shared_log_handle = None
        pending = getattr(self, "_shared_log_pending", None)
        if not pending or getattr(self, "_stopped", False) or not self._panel_subs:
            if pending is not None:
                pending.clear()
            return
        if getattr(self, "_pushing_shared_log", False):
            return
        batch = list(pending)
        pending.clear()
        self._pushing_shared_log = True
        try:
            for item in batch:
                if getattr(self, "_stopped", False) or not self._panel_subs:
                    break
                self.panel_push("log", item)
        finally:
            self._pushing_shared_log = False
        if (
            pending
            and self._shared_log_handle is None
            and not getattr(self, "_stopped", False)
            and self._panel_subs
        ):
            loop = getattr(self.hass, "loop", None)
            if loop is not None:
                self._shared_log_handle = loop.call_later(PUSH_COALESCE_S, self._flush_shared_logs)
    def _on_shared_log_row(self, row: dict[str, Any]) -> None:
        if (
            getattr(self, "_stopped", False)
            or not self._panel_subs
            or getattr(self, "_suppress_shared_log_recursion", False)
        ):
            return
        if self._shared_log_handle is None and not getattr(self, "_pushing_shared_log", False):
            self._pushing_shared_log = True
            try:
                self.panel_push("log", row)
            finally:
                self._pushing_shared_log = False
            loop = getattr(self.hass, "loop", None)
            if (
                self._shared_log_handle is None
                and not getattr(self, "_stopped", False)
                and self._panel_subs
                and loop is not None
            ):
                self._shared_log_handle = loop.call_later(PUSH_COALESCE_S, self._flush_shared_logs)
            return
        pending = self._shared_log_pending
        if pending is None:
            pending = self._shared_log_pending = collections.deque(maxlen=128)
        pending.append(row)
        if self._shared_log_handle is None and not getattr(self, "_pushing_shared_log", False):
            loop = getattr(self.hass, "loop", None)
            if loop is not None:
                self._shared_log_handle = loop.call_later(PUSH_COALESCE_S, self._flush_shared_logs)
    def _shared_log_listener(self, row: dict[str, Any]) -> None:
        if getattr(self, "_stopped", False) or not self._panel_subs:
            return
        loop = getattr(self.hass, "loop", None)
        if loop is not None:
            try:
                if _base.rt.asyncio.get_running_loop() is loop:
                    self._on_shared_log_row(row)
                    return
            except RuntimeError:
                pass
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._on_shared_log_row, row)
            return
        self.panel_push("log", row)
    def panel_subscribe(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Push ``{event, data}`` messages (docs/ui.md, ``unihome/subscribe``) to ``cb``."""
        closed = False

        def safe_cb(payload: dict[str, Any]) -> None:
            if closed:
                return
            try:
                cb(payload)
            except Exception:
                if payload.get("event") == "log":
                    prev_sup = getattr(self, "_suppress_shared_log_recursion", False)
                    self._suppress_shared_log_recursion = True
                    try:
                        _base.rt._LOG.debug("panel subscriber callback failed", exc_info=True)
                    finally:
                        self._suppress_shared_log_recursion = prev_sup
                else:
                    _base.rt._LOG.debug("panel subscriber callback failed", exc_info=True)

        self._panel_subs.append(safe_cb)
        loop = getattr(self.hass, "loop", None)
        if self._shared_log_pending is None:
            self._shared_log_pending = collections.deque(maxlen=128)
        if self._shared_log_cb is None:
            self._shared_log_cb = self._shared_log_listener
        if self._shared_log_cb not in self.logs.listeners:
            self.logs.listeners.append(self._shared_log_cb)
        if self._sample_handle is None and not getattr(self, "_stopped", False) and self._panel_subs and loop is not None:
            self._sample_handle = loop.call_later(_base.rt.SAMPLE_S, self._sample)

        def _unsub() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            if safe_cb in self._panel_subs:
                self._panel_subs.remove(safe_cb)
            if not self._panel_subs:
                if self._shared_log_handle is not None:
                    self._shared_log_handle.cancel()
                    self._shared_log_handle = None
                if self._shared_log_pending is not None:
                    self._shared_log_pending.clear()
                    self._shared_log_pending = None
                if self._shared_log_cb is not None and self._shared_log_cb in self.logs.listeners:
                    self.logs.listeners.remove(self._shared_log_cb)
                self._shared_log_cb = None
                if self._sample_handle is not None:
                    self._sample_handle.cancel()
                    self._sample_handle = None
                if self._flush_handle is not None:
                    self._flush_handle.cancel()
                    self._flush_handle = None
                if getattr(self, "_health_handle", None) is not None:
                    self._health_handle.cancel()
                    self._health_handle = None
                self._dirty.clear()
                state_only = getattr(self, "_dirty_state_only", None)
                if state_only is not None:
                    state_only.clear()

        return _unsub
    def bump_devices_rev(self) -> tuple[int, int]:
        """Advance and return ``(base_rev, rev)`` for versioned panel device deltas."""
        cur = int(getattr(self, "_devices_rev", 1) or 1)
        nxt = cur + 1
        self._devices_rev = nxt
        return cur, nxt
    def panel_push(self, event: str, data: Any) -> None:
        if not self._panel_subs:
            return
        msg = {"event": event, "data": data}
        for cb in tuple(self._panel_subs):
            try:
                cb(msg)
            except Exception:
                _base.rt._LOG.debug("panel push failed")
    @callback
    def _flush_panel(self) -> None:
        self._flush_handle = None
        state_only_cur = getattr(self, "_dirty_state_only", None)
        if getattr(self, "_stopped", False):
            self._dirty.clear()
            if state_only_cur is not None:
                state_only_cur.clear()
            return
        dids, self._dirty = self._dirty, set()
        if state_only_cur is not None:
            state_only = state_only_cur
            self._dirty_state_only = set()
        else:
            state_only = set()
        if not dids or not self._panel_subs:
            return
        ordered = sorted(dids)
        items = self._build_device_delta_items(ordered, state_only)
        if len(items) == 1:
            self.panel_push("device", items[0])
        elif items:
            base_rev, rev = self.bump_devices_rev()
            self.panel_push("devices_delta", {"items": items, "base_rev": base_rev, "rev": rev})
    def sample_latency(self, rows: list[dict[str, Any]] | None = None) -> list[tuple[str, float]]:
        """Record one p50 sample per path; returns what was recorded."""
        out = []
        for row in (rows if rows is not None else self.transport_rows()):
            v = row.get("rtt_ms")
            if v is None:
                continue
            h = self.latency_history.setdefault(row["name"], collections.deque(maxlen=_base.rt.HISTORY))
            h.append(round(float(v), 2))
            out.append((row["name"], h[-1]))
        return out
    def _on_path_health(self, _t: Any) -> None:
        """A path's health changed (supervisor hook): Path Health gets a ``status`` push
        within ``PUSH_COALESCE_S`` instead of waiting for the next latency sample."""
        if getattr(self, "_stopped", False) or not self._panel_subs \
                or getattr(self, "_health_handle", None) is not None:
            return
        self._health_handle = self.hass.loop.call_later(PUSH_COALESCE_S, self._push_path_health)
    @callback
    def _push_path_health(self) -> None:
        self._health_handle = None
        if getattr(self, "_stopped", False) or not self._panel_subs:
            return
        self.panel_push("status", {"counts": self.counts(), "transports": self.transport_rows(), "esphome_ble_proxies": self.esphome_ble_proxies_payload()})
    @callback
    def _sample(self) -> None:
        self._sample_handle = None
        if getattr(self, "_stopped", False) or not self._panel_subs:
            return
        rows = self.transport_rows()
        for name, v in self.sample_latency(rows):
            self.panel_push("latency", {"path": name, "p50_ms": v})
        self.panel_push("status", {"counts": self.counts(), "transports": rows, "esphome_ble_proxies": self.esphome_ble_proxies_payload()})
        self._sample_handle = self.hass.loop.call_later(_base.rt.SAMPLE_S, self._sample)
    # ------------------------------------------------------------ panel data

    def _router_transports(self) -> list[tuple[str, Any]]:
        stack = getattr(self, "stack", None)
        if stack is None:
            return []
        router = getattr(stack, "router", None)
        name_of = getattr(router, "name_of", None)
        out = []
        for t in getattr(stack, "transports", None) or []:
            try:
                name = name_of(t) if callable(name_of) else sa.kind_str(t.kind)
            except Exception:
                name = sa.kind_str(t.kind)
            out.append((name, t))
        return out
    def counts(self) -> dict[str, int]:
        excluded = self.excluded
        if "available" in self.__dict__:
            devs = [d for d in self.hub.devices.values() if d.did not in excluded]
            online = sum(1 for d in devs if self.available(d.did))
            return {"devices": len(devs), "online": online, "offline": len(devs) - online,
                    "entities": len(self.manager.known)}
        total = 0
        online = 0
        for did in self.hub.devices:
            if did in excluded:
                continue
            total += 1
            if self.available(did):
                online += 1
        return {"devices": total, "online": online, "offline": total - online,
                "entities": len(self.manager.known)}
    def transport_rows(self) -> list[dict[str, Any]]:
        """``status.transports``: one row per router path, plus decision rows for paths not built."""
        decisions = {r["kind"]: r for r in sa.health_rows(self.stack)}
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        excluded = self.excluded
        dids = [d for d in self.hub.devices if d not in excluded] if excluded else self.hub.devices
        router_trs = self._router_transports()
        prefix_counts: dict[str, int] = {}
        tr_prefixes: list[str] = []
        for _, tr in router_trs:
            iid = str(getattr(getattr(tr, "health", None), "instance_id", "") or "")
            pfx = iid.split(":", 1)[0].lower() if ":" in iid else ""
            if pfx in _base.rt._BRAND_TRANSPORT_PREFIXES:
                prefix_counts[pfx] = prefix_counts.get(pfx, 0) + 1
                tr_prefixes.append(pfx)
            else:
                tr_prefixes.append("")
        prefix_idx: dict[str, int] = {}
        tr_by_row_name: dict[str, Any] = {}
        for (name, t), pfx in zip(router_trs, tr_prefixes):
            tr_by_row_name[name] = t
            kind = sa.kind_str(t.kind)
            seen.add(kind)
            h = getattr(t, "health", None)
            d = decisions.get(kind, {})
            if pfx:
                prefix_idx[pfx] = prefix_idx.get(pfx, 0) + 1
                label = f"{pfx}#{prefix_idx[pfx]}" if prefix_counts.get(pfx, 0) > 1 else pfx
            else:
                label = name
            try:
                can_reach = t.can_reach
                standby_fn = getattr(t, "is_standby_for", None)
                if callable(standby_fn):
                    n = sum(1 for did in dids if can_reach(did) and not standby_fn(did))
                else:
                    n = sum(1 for did in dids if can_reach(did))
                if n == 0 and hasattr(t, "watched"):
                    n = sum(1 for did in (t.watched or ()) if did not in excluded)
            except Exception:
                n = 0
            connected = bool(getattr(h, "connected", False))
            raw_state = str(getattr(h, "state", "") or "")
            if connected and raw_state in ("", "idle"):
                raw_state = "connected"
            row_rtt = getattr(h, "rtt_ms_ewma", None)
            if connected:
                pool_obj = getattr(t, "pool", None)
                best_fn = getattr(pool_obj, "best_proxy_rtt_ms", None) if pool_obj is not None else None
                if callable(best_fn):
                    with contextlib.suppress(Exception):
                        if (pr := _pos_finite_float(best_fn())) is not None:
                            row_rtt = pr
            row_data: dict[str, Any] = {
                "name": name, "label": label, "kind": kind,
                "state": raw_state or ("connected" if connected else "idle"),
                "connected": connected,
                "rtt_ms": row_rtt,
                "errors": int(getattr(h, "errors", 0) or 0),
                "last_error": str(getattr(h, "last_error", "") or "")[:200],
                "last_error_type": str(getattr(h, "last_error_type", "") or "")[:80],
                "devices": n,
                "push": bool(getattr(t, "supports_push", False)),
                "host": _base.rt._host_of(t),
                "channel": getattr(t, "channel", None),
                "enabled": d.get("enabled", True), "source": d.get("source", "auto"),
                "reason": d.get("reason", ""), "built": True,
            }
            rec_fn = getattr(t, "recovery_snapshot", None)
            if callable(rec_fn):
                with contextlib.suppress(Exception):
                    row_data["mqtt_recovery"] = rec_fn()
            rows.append(row_data)
        for kind, d in decisions.items():
            if kind in seen:
                continue
            state = (
                "disabled"
                if d.get("enabled") is False and d.get("source") == "config"
                else (d.get("state") or "idle")
            )
            rows.append({"name": kind, "label": kind, "kind": kind,
                         "state": state,
                         "connected": False, "rtt_ms": None, "errors": 0,
                         "last_error": str(d.get("error") or "")[:200], "last_error_type": "", "devices": 0, "push": False,
                         "enabled": d.get("enabled"), "source": d.get("source"), "reason": d.get("reason", ""),
                         "built": False})
        if "ble" not in seen:
            ble = getattr(self.stack, "ble", None)
            if ble is not None:
                ble_src = getattr(self.stack, "ble_source", None)
                ble_frames = int((getattr(ble, "stats", None) or {}).get("frames", 0) or 0)
                esp_mgr = getattr(self, "_esphome", None)
                esp_ble = bool(
                    esp_mgr is not None
                    and self.is_esphome_enabled()
                    and getattr(esp_mgr, "_ble_adv_callback", None) is not None
                    and any(
                        getattr(rt_n, "connected", False)
                        and int((getattr(rt_n, "device_info", None) or {}).get("bluetooth_proxy_feature_flags") or 0) > 0
                        for rt_n in (getattr(esp_mgr, "_nodes", None) or {}).values()
                    )
                )
                can_reach_ble = getattr(ble, "can_reach", None)
                ble_devs = 0
                sources_fn = getattr(self.hub, "sources_view", None) or self.hub.sources
                for did in dids:
                    if (callable(can_reach_ble) and can_reach_ble(did)) or any(
                        sa.kind_str(s) == "ble" for s in sources_fn(did)
                    ):
                        ble_devs += 1
                if getattr(ble_src, "active", False) or esp_ble or ble_frames > 0 or ble_devs > 0:
                    ble_rtt: float | None = None
                    if getattr(ble_src, "active", False):
                        sr = _pos_finite_float(getattr(ble_src, "rtt_ms", None))
                        ble_rtt = sr if sr is not None else 0.4
                    if esp_mgr is not None and self.is_esphome_enabled():
                        proxy_rtts: list[float] = []
                        for rt_n in (getattr(esp_mgr, "_nodes", None) or {}).values():
                            if not getattr(rt_n, "connected", False):
                                continue
                            flags = int((getattr(rt_n, "device_info", None) or {}).get("bluetooth_proxy_feature_flags") or 0)
                            if flags <= 0:
                                continue
                            if (cr := _pos_finite_float(getattr(getattr(rt_n, "client", None), "rtt_ms", None))) is not None:
                                proxy_rtts.append(cr)
                        if proxy_rtts:
                            min_p = min(proxy_rtts)
                            ble_rtt = min_p if ble_rtt is None else min(ble_rtt, min_p)
                    if ble_rtt is None:
                        for r_item in rows:
                            if r_item.get("kind") == "esphome_mesh" and (mr := _pos_finite_float(r_item.get("rtt_ms"))) is not None:
                                ble_rtt = mr
                                break
                    rows.append({
                        "name": "ble", "label": "ble", "kind": "ble",
                        "state": "connected", "connected": True,
                        "rtt_ms": ble_rtt, "errors": 0, "last_error": "", "last_error_type": "",
                        "devices": ble_devs, "push": True, "host": "", "channel": "passive",
                        "enabled": True, "source": "auto", "reason": "passive BLE / ESPHome proxy", "built": True,
                    })
        if any(r.get("kind") == "central_mips" and r.get("connected") for r in rows):
            for r in rows:
                if (
                    r.get("kind") == "central_mips"
                    and r.get("built")
                    and not r.get("connected")
                    and not r.get("devices")
                    and r.get("state") in ("idle", "connecting", "no_hub")
                ):
                    r["state"] = "standby"
                    r["errors"] = 0
                    r["last_error"] = ""
                    r["last_error_type"] = ""
        gw_root_connected = [r for r in rows if r.get("kind") == "gateway_root" and r.get("connected")]
        if gw_root_connected:
            connected_local_trs = [
                tr
                for _, tr in router_trs
                if bool(getattr(getattr(tr, "health", None), "connected", False))
                and sa.kind_str(tr.kind) not in ("cloud", "cloud_push", "ha_cloud")
            ]
            for r in rows:
                if r.get("kind") != "gateway_root" or not r.get("built"):
                    continue
                t = tr_by_row_name.get(r["name"])
                bridge = getattr(t, "bridge", None) if t is not None else None
                gw_did_fn = getattr(bridge, "_gateway_did", None) if bridge is not None else None
                gw_did = gw_did_fn() if callable(gw_did_fn) else ""
                if r.get("connected"):
                    if not any(o is not r for o in gw_root_connected):
                        continue
                    can_reach = getattr(t, "can_reach", None)
                    standby_fn = getattr(t, "is_standby_for", None)
                    if callable(can_reach):
                        active_subs = sum(
                            1
                            for did in dids
                            if did != gw_did and can_reach(did) and not (callable(standby_fn) and standby_fn(did))
                        )
                        standby_subs = sum(
                            1
                            for did in dids
                            if did != gw_did and can_reach(did) and callable(standby_fn) and standby_fn(did)
                        )
                        if active_subs == 0 and (
                            standby_subs > 0
                            or any(o is not r and int(o.get("devices") or 0) > 1 for o in gw_root_connected)
                        ):
                            r["state"] = "standby"
                            r["devices"] = 0
                    continue
                if not r.get("devices"):
                    br_devs = (getattr(bridge, "devices", None) or {}).values() if bridge is not None else ()
                    has_stranded = bool(
                        gw_did
                        and any(
                            d_info.did != gw_did
                            and d_info.did not in excluded
                            and getattr(d_info, "parent_did", None) == gw_did
                            and not any(tr.can_reach(d_info.did) for tr in connected_local_trs)
                            for d_info in br_devs
                        )
                    )
                    if not has_stranded:
                        r["state"] = "standby"
                        r["errors"] = 0
                        r["last_error"] = ""
                        r["last_error_type"] = ""
        entries_fn = getattr(getattr(getattr(self, "hass", None), "config_entries", None), "async_entries", None)
        if callable(entries_fn) and not any(r.get("name") == "home_connect" for r in rows):
            with contextlib.suppress(Exception):
                hc_ents = [
                    e for e in (entries_fn("home_connect") or ())
                    if getattr(e, "disabled_by", None) is None and getattr(e, "source", None) != "ignore"
                ]
                if hc_ents:
                    hc_n = sum(1 for d in dids if str(d).startswith("homeconnect:"))
                    is_zh = str(self.language or "").lower().startswith("zh")
                    rows.append({
                        "name": "home_connect",
                        "label": "Home Connect 云端" if is_zh else "Home Connect Cloud",
                        "kind": "ha_cloud",
                        "state": "connected",
                        "connected": True,
                        "rtt_ms": None,
                        "errors": 0,
                        "last_error": "",
                        "last_error_type": "",
                        "devices": hc_n,
                        "push": True,
                        "host": "",
                        "channel": "cloud",
                        "enabled": True,
                        "source": "ha_integration",
                        "reason": "Home Connect HA fallback",
                        "built": True,
                    })
        return rows
    def cloud_payload(self) -> dict[str, Any]:
        acc = self.account
        summ = acc.summary() if acc is not None else {}
        cfg_region = self.option("cloud_region", "cn")
        region = summ.get("region") or cfg_region
        methods = acc.methods(cfg_region) if acc is not None and hasattr(acc, "methods") else []
        return {"logged_in": bool(summ.get("logged_in")), "user": summ.get("user") or "",
                "region": region, "devices": summ.get("devices", 0),
                "last_sync": int(summ["fetched_at"]) if summ.get("fetched_at") else None,
                "methods": methods if acc is not None else []}
    def central_ssh_payload(self, opts: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Secret-free view of the hardware central hub SSH fast-link configuration."""
        src = opts if opts is not None else self.option("central_ssh", {})
        cssh = src.get("central_ssh") if isinstance(src, Mapping) and "central_ssh" in src else src
        if not isinstance(cssh, Mapping):
            cssh = {}
        return {
            "enabled": bool(cssh.get("enabled")),
            "host": str(cssh.get("host") or ""),
            "port": int(cssh.get("port") or 22),
            "user": str(cssh.get("user") or "root"),
            "key_path": str(cssh.get("key_path") or ""),
            "has_password": bool(cssh.get("password")),
            "mode": str(cssh.get("mode") or "ssh_tunnel"),
            "remote_port": int(cssh.get("remote_port") or 0),
            "lan_port": int(cssh.get("lan_port") or 18889),
            "plaintext": bool(cssh.get("plaintext", True)),
        }

    def hubs_payload(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        opts = self.options
        built: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            if r.get("built"):
                built.setdefault(r["kind"], []).append(r)
        xr = (built.get("xiaomihub") or [None])[0]
        xh_disabled = ((opts.get("transports") or {}).get("xiaomihub") or {}).get("enabled") is False
        xh = {"found": xr is not None, "name": "xiaomihub", "host": opts["xiaomihub"].get("host") or "",
              "state": xr["state"] if xr else ("disabled" if xh_disabled else "idle"),
              "rtt_ms": xr["rtt_ms"] if xr else None, "devices": xr["devices"] if xr else None,
              "channel": xr.get("channel") if xr else None}
        hosts = [str(h.get("host") or "") for h in opts.get("central_hosts") or []]
        exp_fn = getattr(self.account, "central_cert_expires", None)
        cert_exp = exp_fn() if callable(exp_fn) else None
        central = [{"name": r["name"], "host": r.get("host") or (hosts[i] if i < len(hosts) else ""),
                    "state": r["state"],
                    "channel": r.get("channel") or "mtls",
                    "rtt_ms": r["rtt_ms"], "devices": r["devices"],
                    "cert_expires": int(cert_exp) if cert_exp else None}
                   for i, r in enumerate(built.get("central_mips") or [])]
        if not central:
            pending_central: dict[str, dict[str, Any]] = {}
            snap_fn = getattr(getattr(self, "stack", None), "snapshot", None)
            snap = snap_fn() if callable(snap_fn) else None
            extra_hubs = snap.get("extra_hubs") if isinstance(snap, Mapping) else None
            for item in (*(extra_hubs or ()), *(opts.get("central_hosts") or ())):
                if isinstance(item, Mapping):
                    h_host = str(item.get("host") or "").strip()
                    h_name = str(item.get("name") or "").strip()
                else:
                    h_host = str(getattr(item, "host", "") or "").strip()
                    h_name = str(getattr(item, "name", "") or "").strip()
                if not h_host:
                    continue
                cur = pending_central.get(h_host)
                if cur is None:
                    pending_central[h_host] = {
                        "name": h_name or h_host,
                        "host": h_host,
                        "state": "waiting_certs",
                        "channel": "mtls",
                        "rtt_ms": None,
                        "devices": None,
                        "cert_expires": int(cert_exp) if cert_exp else None,
                    }
                elif h_name and cur["name"] == h_host:
                    cur["name"] = h_name
            central = list(pending_central.values())
        gw_rows = built.get("gateway_root") or []
        gw_by_host = {str(r["host"]): r for r in gw_rows if r.get("host")}
        raw_gateways = opts.get("gateways") or ()
        ip_to_model: dict[str, str] = {}
        if raw_gateways:
            for d_info in self.hub.devices.values():
                if d_info.ip and d_info.model and d_info.ip not in ip_to_model:
                    ip_to_model[d_info.ip] = d_info.model
        gateways = []
        for g in raw_gateways:
            if not isinstance(g, Mapping):
                continue
            g_host = g.get("host")
            r = gw_by_host.get(str(g_host), {}) if g_host else {}
            model = ip_to_model.get(g_host, "") if g_host else ""
            auto_rec = bool(g.get("auto_recover_mqtt", False))
            rec_snap = r.get("mqtt_recovery")
            if not isinstance(rec_snap, Mapping):
                rec_snap = {
                    "enabled": auto_rec,
                    "status": "idle",
                    "reason": "",
                    "hint": "",
                    "attempts": 0,
                    "max_attempts": 3,
                }
            gateways.append({
                "host": g_host,
                "name": g.get("model_class") or g_host,
                "model": model,
                "rooted": True,
                "state": r.get("state") or "idle",
                "devices": r.get("devices"),
                "last_error": str(r.get("last_error") or "")[:200],
                "auto_recover_mqtt": auto_rec,
                "mqtt_recovery": dict(rec_snap),
            })
        from ..ecosystems import aqara as aqara_mod

        platforms = list(getattr(self.stack, "platforms", None) or [])
        aqara = aqara_mod.hub_rows(opts, platforms)
        central_hosts = [
            {"host": str(h.get("host") or ""), "port": int(h.get("port") or 18883),
             "name": str(h.get("name") or "")}
            for h in opts.get("central_hosts") or []
            if isinstance(h, Mapping) and h.get("host")
        ]
        out: dict[str, Any] = {
            "xiaomihub": xh,
            "central": central,
            "central_hosts": central_hosts,
            "central_ssh": self.central_ssh_payload(opts),
            "gateways": gateways,
            "aqara": aqara,
        }
        zh_fn = getattr(aqara_mod, "zhonghong_hub_row", None)
        if callable(zh_fn):
            out["zhonghong"] = zh_fn(opts, platforms, getattr(self.stack, "transports", ()))
        return out
    def _migrate_in_advanced(self) -> bool:
        """Fast in-memory check for demoting the migration tab into Advanced."""
        opts = getattr(getattr(self, "entry", None), "options", None)
        if isinstance(opts, Mapping):
            panel = opts.get("panel")
            if isinstance(panel, Mapping) and panel.get("migration_adapted"):
                return True
        hub = getattr(self, "hub", None)
        devices = getattr(hub, "devices", None)
        if not devices:
            return False
        ce = getattr(getattr(self, "hass", None), "config_entries", None)
        async_entries = getattr(ce, "async_entries", None)
        if not callable(async_entries):
            return False
        try:
            entries = async_entries()
        except TypeError:
            entries = []
            for dom in _base.rt._MIGRATION_SOURCE_DOMAINS:
                try:
                    entries.extend(async_entries(dom) or ())
                except Exception:
                    return False
        except Exception:
            return False
        if entries is None:
            return False
        for ent in entries:
            if (
                getattr(ent, "domain", None) in _base.rt._MIGRATION_SOURCE_DOMAINS
                and getattr(ent, "disabled_by", None) is None
            ):
                return False
        return True
    def esphome_ble_proxies_payload(self) -> list[dict[str, Any]]:
        """Return BLE-proxy / Mesh-0x2A ESP32 nodes managed by ESPHome (zero I/O)."""
        from ..ecosystems.payload import find_mesh_pool_and_transport

        pool, _ = find_mesh_pool_and_transport(self)
        esp_mgr = getattr(self, "_esphome", None) or getattr(self, "esphome", None)
        esp_on = bool(esp_mgr is not None and self.is_esphome_enabled())

        mgr_by_id: dict[str, dict[str, Any]] = {}
        mgr_by_host: dict[str, dict[str, Any]] = {}
        if esp_on:
            alive_fn = getattr(esp_mgr, "_client_is_alive", None)
            for nid, rt_n in list((getattr(esp_mgr, "_nodes", None) or {}).items()):
                spec = getattr(rt_n, "spec", None)
                dinfo = getattr(rt_n, "device_info", None) or {}
                flags = int(dinfo.get("bluetooth_proxy_feature_flags") or 0) if isinstance(dinfo, Mapping) else 0
                mesh_svc = bool(getattr(rt_n, "supports_mesh_service", False))
                host = str(getattr(spec, "host", "") or "").strip()
                fname = str(getattr(spec, "friendly_name", "") or getattr(spec, "name", "") or nid).strip()
                conn = bool(alive_fn(rt_n)) if callable(alive_fn) else bool(getattr(rt_n, "connected", False))
                cl_rtt = getattr(getattr(rt_n, "client", None), "rtt_ms", None)
                rec = {
                    "node_id": str(nid),
                    "name": fname or str(nid),
                    "host": host,
                    "connected": conn,
                    "rtt_ms": round(cr, 1) if (cr := _pos_finite_float(cl_rtt)) is not None else None,
                    "ble_capable": flags > 0 or mesh_svc,
                    "supports_adv_tx": mesh_svc,
                }
                mgr_by_id[str(nid)] = rec
                if host:
                    mgr_by_host[host.lower()] = rec

        merged: dict[str, dict[str, Any]] = {}
        seen_hosts: set[str] = set()
        raw_proxies = getattr(pool, "proxies", None) if pool is not None else None
        if isinstance(raw_proxies, Mapping):
            for pkey, prow in raw_proxies.items():
                if not isinstance(prow, Mapping):
                    continue
                pid = str(prow.get("node_id") or prow.get("proxy_id") or pkey).strip()
                phost = str(prow.get("host") or "").strip()
                mrec = mgr_by_id.get(pid) or (mgr_by_host.get(phost.lower()) if phost else None)
                host = phost or (mrec["host"] if mrec else "")
                raw_name = str(prow.get("name") or "").strip()
                name = (
                    mrec["name"]
                    if (mrec and (not raw_name or raw_name == pid))
                    else (raw_name or (mrec["name"] if mrec else pid))
                )
                prtt = _pos_finite_float(prow.get("rtt_ms"))
                rtt_ms = round(prtt, 1) if prtt is not None else (mrec["rtt_ms"] if mrec else None)
                conn = bool(prow.get("connected")) or bool(mrec and mrec["connected"])
                key = host.lower() if host else pid.lower()
                if host:
                    seen_hosts.add(host.lower())
                merged[key] = {
                    "proxy_id": str(prow.get("proxy_id") or pid),
                    "node_id": mrec["node_id"] if mrec else pid,
                    "name": name,
                    "room": str(prow.get("room") or "").strip(),
                    "host": host,
                    "connected": conn,
                    "rtt_ms": rtt_ms,
                    "role": str(prow.get("role") or "").strip(),
                    "assigned_devices": int(prow.get("assigned_devices") or 0),
                    "supports_adv_tx": bool(prow.get("supports_adv_tx") or (mrec and mrec["supports_adv_tx"])),
                }

        for nid, mrec in mgr_by_id.items():
            if not mrec["ble_capable"]:
                continue
            hlow = mrec["host"].lower() if mrec["host"] else ""
            if (hlow and hlow in seen_hosts) or nid.lower() in merged:
                continue
            key = hlow or nid.lower()
            merged[key] = {
                "proxy_id": nid,
                "node_id": nid,
                "name": mrec["name"],
                "room": "",
                "host": mrec["host"],
                "connected": mrec["connected"],
                "rtt_ms": mrec["rtt_ms"],
                "role": "",
                "assigned_devices": 0,
                "supports_adv_tx": mrec["supports_adv_tx"],
            }

        role_rank = {"primary": 0, "secondary": 1, "follower": 2, "standby": 3}
        return sorted(
            merged.values(),
            key=lambda r: (
                0 if r["connected"] else 1,
                role_rank.get(r["role"], 4),
                r["name"].lower(),
            ),
        )
    def status_payload(self) -> dict[str, Any]:
        """``unihome/status`` (docs/ui.md)."""
        rows = self.transport_rows()
        if not self.latency_history:
            self.sample_latency(rows)
        return {
            "version": self._cached_integration_version(),
            "counts": self.counts(),
            "transports": rows,
            "latency_history": {k: list(v) for k, v in self.latency_history.items()},
            "cloud": self.cloud_payload(),
            "hubs": self.hubs_payload(rows),
            "mode": self.entry.data.get("mode"),
            "warnings": list(getattr(self.stack, "warnings", None) or []),
            "uptime_s": round(_base.rt.time.time() - self.started),
            "excluded": len(self.excluded),
            "hidden_tabs": hidden_tabs_from_options(dict(self.entry.options)),
            "features": {
                **DEFAULT_FEATURES,
                **(raw_feat if isinstance((raw_feat := self.option("features")), Mapping) else {}),
            },
            "migrate_in_advanced": self._migrate_in_advanced(),
            "ble_self_heal_history": (
                self._mesh_self_healer.history_list()
                if getattr(self, "_mesh_self_healer", None) is not None
                else []
            ),
            "ble_self_heal_pending": (
                self._mesh_self_healer._pending_manual_rows()
                if getattr(self, "_mesh_self_healer", None) is not None
                else []
            ),
            "esphome_ble_proxies": self.esphome_ble_proxies_payload(),
            "router_ble_proxies": (
                self._router_ble.snapshot()
                if getattr(self, "_router_ble", None) is not None
                else []
            ),
        }
    def devices_payload(self) -> dict[str, Any]:
        from ..core.ha_entity_cards import collect_panel_device_rows as collect_ha_entity_card_rows
        from ..ecosystems.appliances import collect_bridged_ha_devices

        is_shadow_fn = getattr(self, "_is_esphome_shadow_device", None)
        if callable(is_shadow_fn):
            dids = [d for d, info in self.hub.devices.items() if not is_shadow_fn(d, info)]
        else:
            dids = list(self.hub.devices)
        home_overrides = self._home_overrides()
        if dids:
            routes = self._routes_batch(dids)
            transports = self._router_transports()
            manual_keys = {k.upper() for k in (self.option("ble_bindkeys") or {})}
            dev_reg, area_reg = self._reg_lookups()
            ent_reg = self._ent_reg_lookup()
            dev_rows = [
                self.device_payload(
                    d,
                    _route=routes.get(d),
                    _transports=transports,
                    _manual_keys=manual_keys,
                    _dev_reg=dev_reg,
                    _area_reg=area_reg,
                    _ent_reg=ent_reg,
                    _home_overrides=home_overrides,
                    _from_batch=True,
                )
                for d in dids
            ]
        else:
            dev_rows = []
        bridged = collect_bridged_ha_devices(self.hass, dev_rows, excluded=self.excluded, lang=self.language)
        video = getattr(self, "video", None)
        if video is not None:
            bridged.extend(video.collect_panel_device_rows())
        lg_mgr = getattr(self, "light_groups", None)
        if lg_mgr is not None:
            bridged.extend(lg_mgr.collect_panel_device_rows())
        if self.is_esphome_enabled() and self.esphome_bridge is not None:
            existing_esp = dev_rows if not bridged else (bridged if not dev_rows else dev_rows + bridged)
            bridged.extend(
                self.esphome_bridge.collect_panel_device_rows(
                    existing_esp, excluded=self.excluded, lang=self.language
                )
            )
        raw_cards = self.option("ha_entity_cards")
        if raw_cards:
            existing_eids = {
                str(e.get("entity_id") or "").strip().lower()
                for row in (dev_rows + bridged)
                for e in (row.get("entities") or ())
                if isinstance(e, Mapping) and e.get("entity_id")
            }
            bridged.extend(
                collect_ha_entity_card_rows(
                    self.hass,
                    raw_cards,
                    existing_entity_ids=existing_eids,
                    lang=self.language,
                )
            )
        if home_overrides:
            for r in bridged:
                did_s = str(r.get("did") or "")
                ov = home_overrides.get(did_s)
                if ov:
                    r["home"] = ov
        self._bridged_ha_cache = {str(r["did"]): r for r in bridged if r.get("did")}
        if bridged:
            dev_rows.extend(bridged)
        room_homes = self._home_lookup_maps(dev_rows, overrides=home_overrides)
        for r in dev_rows:
            if not r.get("home") and r.get("room"):
                inferred_home = self._resolve_device_home(
                    str(r.get("did") or ""),
                    str(r.get("room") or ""),
                    "",
                    overrides=home_overrides,
                    room_homes=room_homes,
                )
                if inferred_home:
                    r["home"] = inferred_home
        rooms_set = {
            str(r["room"])
            for r in dev_rows
            if not r.get("removed") and not r.get("excluded") and r.get("room")
        }
        if not dids and self.account is not None:
            rooms_set |= {str(r) for r in (self.account.summary().get("rooms") or []) if r}
        return {
            "devices": dev_rows,
            "rooms": sorted(rooms_set),
            "rev": int(getattr(self, "_devices_rev", 1) or 1),
        }
    def _routes_batch(self, dids: list[str]) -> dict[str, dict[str, Any]]:
        fn = getattr(self.stack.router, "snapshot", None)
        if not callable(fn) or not dids:
            return {}
        try:
            snap = fn(dids) or {}
            return {d: dict(v) for d, v in snap.items() if isinstance(v, Mapping)}
        except Exception:
            return {}
    def _bindkey(self, info: Any, _manual_keys: set[str] | None = None) -> tuple[str, str | None] | None:
        if info.protocol not in ("ble", "mesh", "ble_mesh") and not info.mac:
            return None
        manual = (
            _manual_keys
            if _manual_keys is not None
            else {k.upper() for k in (self.option("ble_bindkeys") or {})}
        )
        if info.mac and info.mac.upper() in manual:
            return "set", "manual"
        src = self.account.bindkey_source(info.did) if self.account is not None and hasattr(
            self.account, "bindkey_source") else None
        if src:
            return "set", src
        if info.protocol in ("ble", "mesh", "ble_mesh"):
            return "missing", None
        return None
    def _badge_explain(self, did: str, route: Mapping[str, Any]) -> Any:
        if "reason" in route:
            router = getattr(self.stack, "router", None)
            cls, orig_ex = _base.rt._transport_router_explain()
            if (
                cls is not None
                and type(router) is cls
                and "explain" not in getattr(router, "__dict__", {})
                and type(router).explain is orig_ex
            ):
                p0 = route.get("path")
                order = [p0, *(route.get("fallbacks") or ())] if p0 else []
                return {"order": order, "reason": route.get("reason")}
        return self.explain(did)
    def _device_route_state(
        self,
        did: str,
        info: Any,
        *,
        _route: Mapping[str, Any] | None = None,
        _transports: list[tuple[str, Any]] | None = None,
        _skip_ha_merge: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Compute live route telemetry, path list, and route badge for *did*."""
        route = dict(_route) if _route is not None else self.route(did)
        router = getattr(self.stack, "router", None)
        tr_cls, _ = _base.rt._transport_router_explain()
        fast_summary = (
            getattr(router, "path_summary", None)
            if tr_cls is not None
            and type(router) is tr_cls
            and "metrics" not in getattr(router, "__dict__", {})
            and "path_metrics" not in self.__dict__
            else None
        )
        metrics = None if callable(fast_summary) else self.path_metrics(did)
        pending_pins = getattr(self, "pending_pins", None) or {}
        saved_pin = self.pins.get(did) or pending_pins.get(did)
        paths = []
        path_by_name: dict[str, dict[str, Any]] = {}
        first_avail_row: dict[str, Any] | None = None
        first_local_avail_row: dict[str, Any] | None = None
        has_ble_path = False
        for name, t in (_transports if _transports is not None else self._router_transports()):
            kind_s = sa.kind_str(t.kind)
            try:
                reachable = bool(t.can_reach(did))
            except Exception:
                continue
            h = getattr(t, "health", None)
            h_connected = bool(getattr(h, "connected", False))
            configured_offline = False
            if not reachable:
                if kind_s not in _base.rt.LOCAL_KINDS:
                    continue
                has_p = getattr(t, "has_push", None)
                has_live_push = False
                if callable(has_p):
                    try:
                        has_live_push = bool(has_p(did))
                    except Exception:
                        has_live_push = False
                if not has_live_push:
                    has_cfg = getattr(t, "has_configured_device", None)
                    is_cfg = False
                    if h_connected and callable(has_cfg):
                        try:
                            is_cfg = bool(has_cfg(did))
                        except Exception:
                            is_cfg = False
                    if not is_cfg and saved_pin != name:
                        continue
                    configured_offline = True
            if fast_summary is not None:
                p50, is_open = fast_summary(t, did, name)
            else:
                m = (metrics or {}).get(name) or {}
                p50 = m.get("p50_ms")
                is_open = m.get("circuit") == "open"
            if p50 is None and not configured_offline:
                p50 = getattr(h, "rtt_ms_ewma", None)
            is_avail = (not configured_offline) and h_connected and not is_open
            path_row: dict[str, Any] = {
                "name": name,
                "kind": kind_s,
                "p50_ms": p50,
                "available": is_avail,
            }
            if configured_offline:
                path_row["configured"] = True
            paths.append(path_row)
            path_by_name[name] = path_row
            if kind_s == "ble":
                has_ble_path = True
            if is_avail:
                if first_avail_row is None:
                    first_avail_row = path_row
                if first_local_avail_row is None and kind_s in _base.rt.LOCAL_KINDS and kind_s != "ble":
                    first_local_avail_row = path_row
        pinned = route.get("pinned") or saved_pin
        sources_fn = getattr(self.hub, "sources_view", None) or self.hub.sources
        sources = sorted(sa.kind_str(s) for s in sources_fn(did))
        chosen_path = (
            route.get("path")
            or (pinned if pinned and pinned in path_by_name else None)
            or (first_avail_row["name"] if first_avail_row is not None else None)
            or (paths[0]["name"] if paths else None)
        )
        chosen_row = path_by_name.get(chosen_path) if chosen_path else None
        chosen_kind = route.get("kind") or (
            chosen_row["kind"] if chosen_row is not None else (paths[0]["kind"] if paths else None)
        )
        chosen_p50 = route.get("p50_ms")
        if chosen_p50 is None and chosen_row is not None:
            chosen_p50 = chosen_row.get("p50_ms")
        raw_fb = route.get("fallbacks")
        fallbacks = list(raw_fb) if raw_fb else [p["name"] for p in paths if p["name"] != chosen_path]
        promoted_local_push = False
        if not pinned and (not chosen_kind or chosen_kind in bdg.CLOUD_KINDS) and first_local_avail_row is not None:
            if chosen_path and chosen_path != first_local_avail_row["name"] and chosen_path not in fallbacks:
                fallbacks.insert(0, chosen_path)
            chosen_path = first_local_avail_row["name"]
            chosen_kind = first_local_avail_row["kind"]
            chosen_p50 = first_local_avail_row.get("p50_ms")
            promoted_local_push = True
        ble = getattr(getattr(self, "stack", None), "ble", None)
        can_reach_ble = getattr(ble, "can_reach", None) if ble is not None else None
        router_push = getattr(router, "push_sources", None)
        ble_seen = bool(
            has_ble_path
            or "ble" in sources
            or (callable(can_reach_ble) and can_reach_ble(did))
            or (callable(router_push) and any(sa.kind_str(k) == "ble" for k in (router_push(did) or ())))
        )
        promoted_ble = False
        if ble_seen:
            if not has_ble_path:
                ble_entry = {"name": "ble", "kind": "ble", "p50_ms": None, "available": True}
                if not chosen_kind or chosen_kind in bdg.CLOUD_KINDS:
                    paths.insert(0, ble_entry)
                else:
                    paths.append(ble_entry)
            if not pinned and (not chosen_kind or chosen_kind in bdg.CLOUD_KINDS):
                if chosen_path and chosen_path != "ble" and chosen_path not in fallbacks:
                    fallbacks.insert(0, chosen_path)
                chosen_path = "ble"
                chosen_kind = "ble"
                chosen_p50 = None
                promoted_ble = True
        healer = getattr(self, "_mesh_self_healer", None)
        pending_reset = bool(healer is not None and healer.is_pending_reset_did(did))
        tr_list = _transports if _transports is not None else self._router_transports()
        lan_push_st: str | None = None
        has_local_push = bool(ble_seen)
        has_cloud_push = False
        for _tname, tr in tr_list:
            tk = sa.kind_str(getattr(tr, "kind", ""))
            th = getattr(tr, "health", None)
            t_conn = bool(getattr(th, "connected", True)) if th is not None else True
            if tk == "miio_lan" and lan_push_st is None:
                lps_fn = getattr(tr, "lan_push_state", None)
                if callable(lps_fn):
                    with contextlib.suppress(Exception):
                        cand_st = str(lps_fn(did) or "")
                        if cand_st and cand_st != "unknown":
                            lan_push_st = cand_st
            if not t_conn or not getattr(tr, "supports_push", False):
                continue
            is_sb = getattr(tr, "is_standby_for", None)
            if callable(is_sb):
                with contextlib.suppress(Exception):
                    if is_sb(did):
                        continue
            has_vp = getattr(tr, "has_verified_push", None)
            has_p = getattr(tr, "has_push", None)
            pushed = False
            with contextlib.suppress(Exception):
                if callable(has_vp):
                    pushed = bool(has_vp(did))
                elif callable(has_p):
                    pushed = bool(has_p(did))
                elif callable(getattr(tr, "can_reach", None)):
                    pushed = bool(tr.can_reach(did))
            if pushed:
                if tk in _base.rt.LOCAL_KINDS:
                    has_local_push = True
                elif tk == "cloud_mqtt":
                    has_cloud_push = True
        if has_local_push:
            sync_mode = "local_push"
        elif has_cloud_push:
            sync_mode = "cloud_push"
        elif chosen_kind in _base.rt.LOCAL_KINDS:
            sync_mode = "local_poll"
        else:
            sync_mode = "cloud_poll"
        state_row: dict[str, Any] = {
            "did": did,
            "online": self.available(did),
            "pending_reset": pending_reset,
            "path": chosen_path,
            "kind": chosen_kind,
            "p50_ms": chosen_p50,
            "p95_ms": route.get("p95_ms"),
            "circuit": route.get("circuit"),
            "fallbacks": fallbacks,
            "pinned": pinned or None,
            "paths": paths,
            "sources": sources,
            "sync_mode": sync_mode,
        }
        if lan_push_st is not None:
            state_row["lan_push"] = lan_push_st
        explain = (
            {"order": [chosen_path, *fallbacks], "reason": "ble_push"}
            if promoted_ble
            else (
                {"order": [chosen_path, *fallbacks], "reason": "local_push"}
                if promoted_local_push
                else self._badge_explain(did, route)
            )
        )
        state_row["badge"] = bdg.route_badge(state_row, explain, lang=self.language)
        if (
            not _skip_ha_merge
            and getattr(getattr(self, "hass", None), "config_entries", None) is not None
            and (
                did.startswith(_base.rt._APPLIANCE_PREFIXES)
                or getattr(info, "protocol", "") in _base.rt._BRIDGED_PROTOCOLS
            )
        ):
            from ..ecosystems.appliances import _active_bridged_entries, merge_matched_ha_into_row

            if _active_bridged_entries(self.hass):
                tmp_keys: list[str] = []
                for k, v in (
                    ("mac", getattr(info, "mac", None)),
                    ("model", getattr(info, "model", None)),
                    ("name", getattr(info, "name", None)),
                ):
                    if v and k not in state_row:
                        state_row[k] = v
                        tmp_keys.append(k)
                info_extra = getattr(info, "extra", None)
                if isinstance(info_extra, Mapping):
                    for k in ("ha_id", "vib"):
                        v = info_extra.get(k)
                        if v and k not in state_row:
                            state_row[k] = v
                            tmp_keys.append(k)
                try:
                    merge_matched_ha_into_row(
                        self.hass, state_row, include_entities=False, lang=self.language
                    )
                finally:
                    for k in tmp_keys:
                        state_row.pop(k, None)
        return state_row, route
    def _missing_device_payload(self, did: str) -> dict[str, Any]:
        cached = self._bridged_ha_cache.get(did)
        if cached is not None:
            return dict(cached)
        if did.startswith("ha_"):
            from ..ecosystems.appliances import collect_bridged_ha_devices

            for row in collect_bridged_ha_devices(self.hass, (), excluded=self.excluded):
                self._bridged_ha_cache[str(row["did"])] = row
            if did in self._bridged_ha_cache:
                return dict(self._bridged_ha_cache[did])
        if did.startswith("video_") and getattr(self, "video", None) is not None:
            for row in self.video.collect_panel_device_rows():
                self._bridged_ha_cache[str(row["did"])] = row
            if did in self._bridged_ha_cache:
                return dict(self._bridged_ha_cache[did])
        if did.startswith("group.uh_") and getattr(self, "light_groups", None) is not None:
            for row in self.light_groups.collect_panel_device_rows():
                self._bridged_ha_cache[str(row["did"])] = row
            if did in self._bridged_ha_cache:
                return dict(self._bridged_ha_cache[did])
        if did.startswith("esphome:") and self.is_esphome_enabled() and self.esphome_bridge is not None:
            for row in self.esphome_bridge.collect_panel_device_rows(excluded=self.excluded, lang=self.language):
                self._bridged_ha_cache[str(row["did"])] = row
            if did in self._bridged_ha_cache:
                return dict(self._bridged_ha_cache[did])
        if did.startswith("ha_ent:"):
            from ..core.ha_entity_cards import collect_panel_device_rows as collect_ha_entity_card_rows

            for row in collect_ha_entity_card_rows(self.hass, self.option("ha_entity_cards"), lang=self.language):
                self._bridged_ha_cache[str(row["did"])] = row
            if did in self._bridged_ha_cache:
                return dict(self._bridged_ha_cache[did])
        return {"did": did, "removed": True}
    def device_state_payload(
        self,
        did: str,
        *,
        _route: Mapping[str, Any] | None = None,
        _transports: list[tuple[str, Any]] | None = None,
        _ent_reg: Any = None,
    ) -> dict[str, Any]:
        """Lightweight incremental push payload for prop/availability/route updates."""
        info = self.hub.device(did)
        if info is None:
            return self._missing_device_payload(did)
        row, _ = self._device_route_state(did, info, _route=_route, _transports=_transports)
        cur_vals_fn = getattr(self.manager, "entity_cur_vals", None)
        if callable(cur_vals_fn):
            evals = cur_vals_fn(did, _ent_reg=_ent_reg)
            if evals:
                row["entity_vals"] = evals
        return row

    def device_payload(
        self,
        did: str,
        *,
        _route: Mapping[str, Any] | None = None,
        _transports: list[tuple[str, Any]] | None = None,
        _manual_keys: set[str] | None = None,
        _dev_reg: Any = None,
        _area_reg: Any = None,
        _ent_reg: Any = None,
        _home_overrides: Mapping[str, str] | None = None,
        _room_homes: tuple[dict[str, set[str]], dict[str, set[str]], set[str]] | None = None,
        _from_batch: bool = False,
    ) -> dict[str, Any]:
        """One ``unihome/devices`` row (docs/ui.md). Never carries tokens or keys."""
        info = self.hub.device(did)
        if info is None:
            return self._missing_device_payload(did)
        state_row, _route_dict = self._device_route_state(
            did, info, _route=_route, _transports=_transports, _skip_ha_merge=True
        )
        ent_rows = self.manager.entity_rows(did, _ent_reg=_ent_reg)
        dev_cat, grp_counts = _base.rt.classify_and_tally_device(
            info.model or "", str(info.urn or ""), ent_rows
        )
        dev_name, dev_room = self._reg_name_and_room(did, info, _dev_reg=_dev_reg, _area_reg=_area_reg)
        extra = getattr(info, "extra", None) or {}
        base_home = str(extra.get("home") or extra.get("home_name") or "").strip() if isinstance(extra, Mapping) else ""
        if _from_batch:
            ovr_val = str((_home_overrides or {}).get(did) or "").strip()
            dev_home = ovr_val or base_home
        else:
            dev_home = self._resolve_device_home(
                did,
                dev_room,
                base_home,
                overrides=_home_overrides,
                room_homes=_room_homes,
            )
        row: dict[str, Any] = {
            **state_row,
            "name": dev_name,
            "model": info.model,
            **({"model_name": pname} if (pname := self.product_name(info.model)) else {}),
            "room": dev_room,
            **({"home": dev_home} if dev_home else {}),
            "protocol": info.protocol,
            "parent_did": info.parent_did,
            "category": dev_cat,
            "entity_groups": grp_counts,
            "entities": ent_rows,
            "excluded": did in self.excluded,
        }
        if info.ip:
            row["ip"] = info.ip
        if info.mac:
            row["mac"] = info.mac.upper()
        if isinstance(extra, Mapping):
            ha_id_val = str(extra.get("ha_id") or "").strip()
            vib_val = str(extra.get("vib") or "").strip()
            if ha_id_val:
                row["ha_id"] = ha_id_val
            if vib_val:
                row["vib"] = vib_val
            for gkey in ("members", "group_members", "child_dids", "member_dids"):
                raw_m = extra.get(gkey)
                if not raw_m and isinstance(extra.get("extra"), Mapping):
                    raw_m = extra["extra"].get(gkey)
                if isinstance(raw_m, (list, tuple, set)) and raw_m:
                    row["group_members"] = [str(x) for x in raw_m if x]
                    break
        if info.urn:
            row["urn"] = info.urn
        if dev_cat == "lock" or ".lock." in str(info.model or "").lower() or ":lock:" in str(info.urn or "").lower():
            video = getattr(self, "video", None)
            if video is not None:
                lc_eid = video.resolve_lock_camera_entity(did, dev_room)
                if lc_eid:
                    row["lock_camera_eid"] = lc_eid
                if not _from_batch:
                    row["camera_choices"] = video.list_camera_choices()
        sw = _base.rt.sw_version(info)
        if sw:
            row["fw_version"] = sw
        surl = _base.rt._spec_page_url(info.model, info.urn)
        if surl:
            row["spec_url"] = surl
        bk = self._bindkey(info, _manual_keys=_manual_keys)
        if bk is not None:
            row["bindkey"] = bk[0]
            if bk[1]:
                row["bindkey_source"] = bk[1]
        if (
            not _from_batch
            and getattr(getattr(self, "hass", None), "config_entries", None) is not None
            and (
                did.startswith(_base.rt._APPLIANCE_PREFIXES)
                or getattr(info, "protocol", "") in _base.rt._BRIDGED_PROTOCOLS
            )
        ):
            from ..ecosystems.appliances import merge_matched_ha_into_row

            merge_matched_ha_into_row(self.hass, row, include_entities=True, lang=self.language)
            if not row.get("home") and row.get("room"):
                inferred = self._resolve_device_home(
                    did,
                    str(row.get("room") or ""),
                    base_home,
                    overrides=_home_overrides,
                    room_homes=_room_homes,
                )
                if inferred:
                    row["home"] = inferred
        return row
    def path_metrics(self, did: str) -> dict[str, Any]:
        fn = getattr(self.stack.router, "metrics", None)
        if not callable(fn):
            return {}
        try:
            return dict(fn(did) or {})
        except Exception:
            return {}
    def explain(self, did: str) -> Any:
        """``router.explain(did)`` when the router offers it (lane route), else None."""
        fn = getattr(self.stack.router, "explain", None)
        if not callable(fn):
            return None
        try:
            return fn(did)
        except Exception:
            return None
    def route(self, did: str) -> dict[str, Any]:
        fn = getattr(self.stack.router, "snapshot", None)
        if not callable(fn):
            return {}
        try:
            return dict((fn([did]) or {}).get(did) or {})
        except Exception:
            return {}
    def status(self) -> dict[str, Any]:
        """Compact status for diagnostics (secret free)."""
        st = self.stack
        metrics = getattr(st.router, "metrics", None)
        snap = getattr(st, "snapshot", None)
        try:
            router = (snap() or {}).get("router") if callable(snap) else None
        except Exception:
            router = None
        return {
            "mode": self.entry.data.get("mode"),
            "cloud_logged_in": self.cloud_payload()["logged_in"],
            "account": self.account.summary() if self.account is not None else None,
            "warnings": list(getattr(st, "warnings", None) or []),
            "router": router,
            "router_metrics": _base.rt._safe(metrics),
            "ble": getattr(getattr(st, "ble", None), "stats", None),
            "transports": self.transport_rows(),
            "devices": len(self.hub.devices),
            "entities": len(self.manager.known),
            "uptime_s": round(_base.rt.time.time() - self.started),
        }
    # ---------------------------------------------------------------- pins

    def apply_pins(self) -> dict[str, str]:
        """Push the stored path pins (options ``pins``) into the router.

        A pin whose path cannot reach its device yet (cold boot, path still connecting) stays
        pending and is applied when the device shows up or comes online."""
        prev_pins = dict(getattr(self, "pins", {}) or {})
        want = {str(k): str(v) for k, v in (self.option("pins") or {}).items() if v}
        for did in set(self.pins) - set(want):
            self._router_pin(did, None)
        applied = {
            did: name
            for did, name in want.items()
            if self.pins.get(did) == name or self._router_pin(did, name)
        }
        self.pins = applied
        self.pending_pins = {d: n for d, n in want.items() if d not in applied}
        changed_dids = {
            did for did in set(prev_pins) | set(applied) if prev_pins.get(did) != applied.get(did)
        }
        if changed_dids:
            fast_bo = getattr(self, "_fast_occ_backoff", None)
            poll_bo = getattr(self, "_poll_backoff", None)
            fast_lan = getattr(self, "_fast_lan_state", None)
            for did in changed_dids:
                if isinstance(fast_bo, dict):
                    fast_bo.pop(did, None)
                if isinstance(poll_bo, dict):
                    poll_bo.pop(did, None)
                if isinstance(fast_lan, dict):
                    fast_lan.pop(did, None)
            poll_task = getattr(self, "_poll_task", None)
            if (
                poll_task is not None
                and not poll_task.done()
                and int(getattr(self, "_poll_interval", 0) or 0) > _base.rt.FAST_OCCUPANCY_POLL_S
                and self._has_fast_occupancy_targets()
            ):
                self._restart_polling()
        return want
    def _retry_pin(self, did: str) -> None:
        name = self.pending_pins.get(did)
        if name is not None and self._router_pin(did, name, quiet=True):
            self.pins[did] = name
            del self.pending_pins[did]
            mark_fn = getattr(self, "_mark_dirty", None)
            if callable(mark_fn):
                mark_fn(did, state_only=True)
    def _router_pin(self, did: str, name: str | None, *, quiet: bool = False) -> bool:
        pin = getattr(self.stack.router, "pin", None)
        if not callable(pin):
            return False
        try:
            # Pin by path name so multi-instance paths (e.g. "gateway_root#2") stay distinct.
            pin(did, name or None)
            return True
        except ValueError:
            if not quiet:
                _base.rt._LOG.info("path pin for one device waits until its path can reach it")
            return False
        except Exception as e:
            _base.rt._LOG.warning("router pin for one device failed: %s", type(e).__name__)
            return False
    def can_pin(self) -> bool:
        return callable(getattr(self.stack.router, "pin", None))
