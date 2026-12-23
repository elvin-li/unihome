# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'pool' == '__init__' else _il.import_module('.pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyPoolSplitMixin2:
    __slots__ = ()

    def _breaker_for(self, proxy_key: str) -> ProxyCircuitBreaker:
        br = self._breakers.get(proxy_key)
        if br is None:
            if len(self._breakers) >= _MAX_PROXY_TRACKERS:
                self._evict_tracker(self._breakers)
            br = ProxyCircuitBreaker()
            self._breakers[proxy_key] = br
        return br
    def _health_for(self, proxy_key: str) -> ProxyHealth:
        h = self._health.get(proxy_key)
        if h is None:
            if len(self._health) >= _MAX_PROXY_TRACKERS:
                self._evict_tracker(self._health)
            h = ProxyHealth()
            self._health[proxy_key] = h
        return h
    def _effective_rtt(self, proxy_key: str, client: Any | None) -> float | None:
        if client is not None:
            rtt = _finite_float(getattr(client, "rtt_ms", None))
            if rtt is not None:
                return rtt
        return _finite_float(self._health_seeds.get(proxy_key, {}).get("rtt_ms"))
    def _snapshot_client_rtt(self, proxy_key: str, client: Any | None) -> None:
        if client is None:
            return
        if (self._configs or self._shared_nodes) and proxy_key not in self._configs and proxy_key not in self._shared_nodes:
            return
        rtt = _finite_float(getattr(client, "rtt_ms", None))
        if rtt is not None:
            clamped = round(max(1.0, min(2000.0, rtt)), 2)
            seed = self._health_seeds.get(proxy_key)
            if seed is None:
                seed = {}
                _put_lru(self._health_seeds, proxy_key, seed, _MAX_HEALTH_SEEDS)
            else:
                self._health_seeds.move_to_end(proxy_key)
            seed["rtt_ms"] = clamped
    def export_health_seeds(self) -> dict[str, dict[str, float]]:
        """Export bounded per-proxy RTT, RSSI, and success-rate hints for fast restart warm-up."""
        out: dict[str, dict[str, float]] = {}
        seen: set[str] = set()
        for key in (*self._clients, *self._health, *self._health_seeds):
            if key in seen:
                continue
            seen.add(key)
            if len(out) >= _MAX_HEALTH_SEEDS:
                break
            entry: dict[str, float] = {}
            seed = self._health_seeds.get(key, {})
            rtt = self._effective_rtt(key, self._clients.get(key))
            if rtt is not None:
                entry["rtt_ms"] = round(max(1.0, min(2000.0, rtt)), 2)
            h = self._health.get(key)
            ema_rssi = h.ema_rssi if (h is not None and h.ema_rssi is not None) else _finite_float(seed.get("ema_rssi"))
            if ema_rssi is not None:
                entry["ema_rssi"] = round(max(-127.0, min(0.0, ema_rssi)), 2)
            if h is not None and (h.successes > 0.0 or h.failures > 0.0):
                entry["success_rate"] = round(max(0.0, min(1.0, h.success_rate)), 4)
            elif (seed_sr := _finite_float(seed.get("success_rate"))) is not None:
                entry["success_rate"] = round(max(0.0, min(1.0, seed_sr)), 4)
            if entry:
                out[key] = entry
        return out
    def import_health_seeds(self, seeds: Mapping[str, Any]) -> None:
        """Restore persisted per-proxy RTT, RSSI, and success-rate hints before ranking."""
        if not isinstance(seeds, Mapping):
            return
        for raw_key, raw_vals in seeds.items():
            key = str(raw_key or "").strip()
            if not key or not isinstance(raw_vals, Mapping):
                continue
            if len(self._health_seeds) >= _MAX_HEALTH_SEEDS and key not in self._health_seeds:
                break
            cleaned: dict[str, float] = {}
            if (raw_rtt := _finite_float(raw_vals.get("rtt_ms"))) is not None:
                rtt = round(max(1.0, min(2000.0, raw_rtt)), 2)
                cleaned["rtt_ms"] = rtt
                cl = self._clients.get(key)
                if cl is not None and getattr(cl, "rtt_ms", None) is None:
                    cl.rtt_ms = rtt
            if (raw_rssi := _finite_float(raw_vals.get("ema_rssi"))) is not None:
                rssi = round(max(-127.0, min(0.0, raw_rssi)), 2)
                cleaned["ema_rssi"] = rssi
                h = self._health_for(key)
                if h.ema_rssi is None:
                    h.ema_rssi = rssi
            if (raw_sr := _finite_float(raw_vals.get("success_rate"))) is not None:
                sr = round(max(0.0, min(1.0, raw_sr)), 4)
                cleaned["success_rate"] = sr
                h = self._health_for(key)
                if h.successes == 0.0 and h.failures == 0.0:
                    h.successes = sr * 6.0
                    h.failures = (1.0 - sr) * 6.0
            if cleaned:
                self._health_seeds[key] = cleaned
    def _spawn_bg(self, coro: Awaitable[object], *, name: str = "") -> None:
        _spawn_bg_task(self._bg_tasks, coro, name=name)
    @property
    def has_connected_proxy(self) -> bool:
        return any(bool(getattr(c, "connected", False)) for c in self._clients.values())
    @property
    def has_unconflicted_proxy(self) -> bool:
        return any(
            bool(getattr(c, "connected", False)) and not bool(getattr(c, "subscription_conflict", False))
            for c in self._clients.values()
        )
    @property
    def has_gatt_proxy(self) -> bool:
        if self.active_session is not None:
            return True
        for c in self._clients.values():
            if not bool(getattr(c, "connected", False)):
                continue
            flags = int(getattr(getattr(c, "device_info_obj", None), "bluetooth_proxy_feature_flags", 0) or 0)
            active_ok = bool(getattr(c, "supports_active_connections", flags & BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS))
            if active_ok and int(getattr(c, "connections_free", 0) or 0) > 0:
                return True
        return False
    @property
    def has_adv_tx(self) -> bool:
        return any(
            bool(getattr(c, "connected", False) and getattr(c, "supports_adv_tx", False))
            for c in self._clients.values()
        )
    @property
    def adv_tx_proxy_keys(self) -> list[str]:
        return [
            k for k, c in self._clients.items()
            if getattr(c, "connected", False) and getattr(c, "supports_adv_tx", False)
        ]
    def best_proxy_rtt_ms(self) -> float | None:
        """Return lowest finite proxy TCP RTT (ms) across connected proxies, if available."""
        best: float | None = None
        for key, cl in self._clients.items():
            if not getattr(cl, "connected", False):
                continue
            rtt = self._effective_rtt(key, cl)
            if rtt is not None and (best is None or rtt < best):
                best = rtt
        return best
    def _build_proxy_row(self, key: str, *, cfg: ProxyConfig | None, assigned: int) -> dict[str, Any]:
        client = self._clients.get(key)
        br = self._breakers.get(key)
        h = self._health.get(key)
        seed = self._health_seeds.get(key, {})
        rtt = getattr(client, "rtt_ms", None) if client else seed.get("rtt_ms")
        ema_rssi = h.ema_rssi if (h is not None and h.ema_rssi is not None) else seed.get("ema_rssi")
        ema_ack_ms = h.ema_ack_ms if h is not None else None
        sr = h.success_rate if h is not None else seed.get("success_rate", 0.75)
        row: dict[str, Any] = {
            "proxy_id": key,
            "node_id": key,
            "name": (cfg.name or key) if cfg is not None else key,
            "room": cfg.room if cfg is not None else (str(getattr(client, "room", "") or "") if client is not None else ""),
            "connected": bool(getattr(client, "connected", False)),
            "connections_free": int(getattr(client, "connections_free", 0) or 0) if client is not None else 0,
            "connections_limit": int(getattr(client, "connections_limit", 0) or 0) if client is not None else 0,
            "supports_adv_tx": bool(getattr(client, "supports_adv_tx", False)) if client is not None else False,
            "breaker": br.state.value if br is not None else BreakerState.CLOSED.value,
            "rtt_ms": round(float(rtt), 1) if isinstance(rtt, (int, float)) else None,
            "ema_rssi": round(float(ema_rssi), 1) if isinstance(ema_rssi, (int, float)) else None,
            "ema_ack_ms": round(float(ema_ack_ms), 1) if isinstance(ema_ack_ms, (int, float)) else None,
            "assigned_devices": assigned,
            "role": self._cluster_roles.get(key, "standby"),
            "election_score": self._cluster_scores.get(key),
            "success_rate": round(float(sr), 4) if isinstance(sr, (int, float)) else 0.75,
            "adv_tx_ok": h.adv_tx_ok if h is not None else 0,
            "adv_tx_err": h.adv_tx_err if h is not None else 0,
            "gatt_tx_ok": h.gatt_tx_ok if h is not None else 0,
            "gatt_tx_err": h.gatt_tx_err if h is not None else 0,
            "subscription_confirmed": bool(getattr(client, "subscription_confirmed", False)) if client is not None else False,
            "subscription_conflict": bool(getattr(client, "subscription_conflict", False)) if client is not None else False,
            "scanner_state": getattr(client, "scanner_state", None) if client is not None else None,
            "scanner_mode": getattr(client, "scanner_mode", None) if client is not None else None,
            "source": "configured" if cfg is not None else "esphome",
        }
        if cfg is not None:
            row["host"] = cfg.host
            row["port"] = cfg.port
        elif client is not None:
            host = str(getattr(client, "host", "") or "").strip()
            if host:
                row["host"] = host
                row["port"] = int(getattr(client, "port", 6053) or 6053)
        return row
    @property
    def proxies(self) -> dict[str, dict[str, Any]]:
        """Configured and shared ESPHome proxy status rows keyed by proxy identifier."""
        self.elect_cluster_roles()
        assign_counts: dict[str, int] = {}
        for aff in self._device_affinity.values():
            if aff.owner_proxy:
                assign_counts[aff.owner_proxy] = assign_counts.get(aff.owner_proxy, 0) + 1
        rows: dict[str, dict[str, Any]] = {}
        for key, cfg in self._configs.items():
            rows[key] = self._build_proxy_row(key, cfg=cfg, assigned=assign_counts.get(key, 0))
        for nid in self._shared_nodes:
            rows[nid] = self._build_proxy_row(nid, cfg=None, assigned=assign_counts.get(nid, 0))
        return rows
    def mismatched_network_ids(self, now: float | None = None) -> list[str]:
        """Return hex Network IDs seen in nearby ``0x1828`` ads that do not match the active decoder."""
        t = time.monotonic() if now is None else now
        cutoff = t - self._candidate_ttl_s
        dec = self.decoder
        nids: set[str] = set()
        for k, entry in list(self._nearby_proxies.items()):
            if entry.last_seen < cutoff:
                self._nearby_proxies.pop(k, None)
                continue
            sd = entry.service_data
            if len(sd) >= 9 and sd[0] == 0x00:
                adv_nid = sd[1:9]
                if dec is None or not hmac.compare_digest(adv_nid, dec.network_id):
                    nids.add(adv_nid.hex())
        return sorted(nids)
    def recheck_nearby_network_matches(self) -> int:
        """Re-evaluate cached ``0x1828`` proxies against the current decoder; return matched count."""
        dec = self.decoder
        if dec is None:
            return 0
        dec_nid = dec.network_id
        topo_key = (getattr(self.state, "_rev", 0), len(dec.device_keys))
        now = time.monotonic()
        cutoff = now - self._candidate_ttl_s
        matched_count = 0
        for k, entry in list(self._nearby_proxies.items()):
            if entry.last_seen < cutoff:
                self._nearby_proxies.pop(k, None)
                continue
            if entry.cached_nid == dec_nid and entry.cached_topo_key == topo_key:
                matched, matched_addr = entry.cached_matched, entry.cached_matched_addr
            else:
                matched, matched_addr = dec.match_proxy_adv(entry.service_data)
                entry.cached_nid = dec_nid
                entry.cached_topo_key = topo_key
                entry.cached_matched = matched
                entry.cached_matched_addr = matched_addr
            if not matched:
                continue
            matched_count += 1
            prev = self._candidates.get(k)
            if prev is not None:
                prev.address_type = entry.address_type
                prev.rssi = entry.rssi
                prev.last_seen = max(prev.last_seen, entry.last_seen)
                if matched_addr is not None:
                    prev.matched_addr = matched_addr
            else:
                self._candidates[k] = ProxyCandidate(
                    proxy_key=entry.proxy_key,
                    ble_mac=entry.ble_mac,
                    address_type=entry.address_type,
                    rssi=entry.rssi,
                    last_seen=entry.last_seen,
                    matched_addr=matched_addr,
                    ema_rssi=float(entry.rssi),
                )
        if len(self._candidates) > _MAX_CANDIDATES:
            _prune_stale_entries(self._candidates, cutoff, cap_to=_MAX_CANDIDATES)
        if matched_count:
            self._gatt_wake.set()
        return matched_count
    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-safe status snapshot for the panel and diagnostics."""
        now = time.monotonic()
        proxies = list(self.proxies.values())
        sess = self._session
        all_sessions = self.active_sessions
        return {
            "connected": self.has_connected_proxy,
            "proxy_count": len(proxies),
            "proxies": proxies,
            "cluster": self.cluster_snapshot(now=now),
            "subscription_conflicts": [str(p["proxy_id"]) for p in proxies if p.get("subscription_conflict")],
            "mismatched_network_ids": self.mismatched_network_ids(),
            "adv_tx_proxies": self.adv_tx_proxy_keys,
            "active_proxy": sess.proxy_key if sess is not None else "",
            "active_mac": sess.ble_mac if sess is not None else "",
            "gatt_session": (
                {
                    "proxy": sess.proxy_key,
                    "ble_mac": sess.ble_mac,
                    "mtu": sess.mtu,
                    "rssi": sess.rssi,
                    "uptime_s": round(max(0.0, now - sess.connected_at), 1),
                }
                if sess is not None
                else None
            ),
            "gatt_sessions": [
                {
                    "proxy": s.proxy_key,
                    "ble_mac": s.ble_mac,
                    "mtu": s.mtu,
                    "rssi": s.rssi,
                    "uptime_s": round(max(0.0, now - s.connected_at), 1),
                }
                for s in all_sessions
            ],
            "device_assignments": self.device_assignments_snapshot(now=now),
            "adv_tx": self.has_adv_tx,
            "adv_total": self.adv_total,
            "candidate_count": len(self._candidates),
            "nearby_1828_count": len(self._nearby_proxies),
            "mesh_gatt_rx_total": self.mesh_gatt_rx_total,
            "mesh_tx_total": self.mesh_tx_total,
            "last_gatt_error": self.last_gatt_error,
        }
    def remove_proxy(self, proxy_id: str) -> None:
        """Remove a configured standalone proxy entry and stop its background loop."""
        pid = str(proxy_id or "").strip()
        if not pid:
            return
        self.set_proxies([c for k, c in self._configs.items() if k != pid])
    async def scan_proxies(self) -> list[dict[str, Any]]:
        """Return currently known proxy rows."""
        return list(self.proxies.values())
    async def reconnect_gatt(self, *, did: str = "", mac: str = "") -> dict[str, Any]:
        """Drop the active GATT proxy session and immediately connect the highest-RSSI candidate."""
        await self._disconnect_session()
        target_mac = str(mac or "").strip().upper()
        if did and not target_mac:
            dev = self.state.devices.get(did)
            if dev is not None and dev.mac:
                target_mac = dev.mac.upper()
        best = None
        if target_mac:
            best = max(
                (c for c in self._candidates.values() if c.ble_mac.upper() == target_mac),
                key=lambda c: c.rssi,
                default=None,
            )
        if best is None:
            best = self.select_best_candidate(ignore_backoff=True)
        if best is None:
            return {"connected": False, "reason": "no_candidate"}
        ok = await self.connect_gatt_candidate(best)
        return {"connected": ok, "proxy_key": best.proxy_key, "mac": best.ble_mac}
    @staticmethod
    def _is_ble_capable_node(manager: Any, node_id: str) -> bool:
        flags_fn = getattr(manager, "ble_feature_flags", None)
        svc_fn = getattr(manager, "has_service", None)
        if not callable(flags_fn) and not callable(svc_fn):
            return True
        if callable(flags_fn):
            with contextlib.suppress(TypeError, ValueError):
                if int(flags_fn(node_id) or 0) > 0:
                    return True
        if callable(svc_fn) and bool(svc_fn(node_id, "send_mesh_pdu")):
            return True
        return False
    def attach_esphome_manager(self, manager: Any) -> Callable[[], None]:
        """Share existing ``EspHomeManager`` ``:6053`` sockets without opening duplicates."""
        self._attached_managers.append(manager)
        for nid in manager.node_ids():
            if manager.get_client(nid) is not None and self._is_ble_capable_node(manager, nid):
                self._bind_shared_node(manager, nid)

        bound_tracked = False
        if (
            getattr(manager, "_tracked_addrs", None) is None
            and getattr(manager, "_ble_adv_callback", None) in (None, self.adapter.ingest_advertisement)
            and callable(getattr(manager, "set_tracked_addrs", None))
        ):
            manager.set_tracked_addrs(self._tracked_addr_ints)
            bound_tracked = True

        def _on_node(node_id: str, connected: bool) -> None:
            if connected and self._is_ble_capable_node(manager, node_id):
                self._bind_shared_node(manager, node_id)
            else:
                self._unbind_shared_node(node_id)

        def _on_adv(adv: Advertisement) -> None:
            already_forwarded = getattr(manager, "_ble_adv_callback", None) == self.adapter.ingest_advertisement
            self.ingest_advertisement(
                adv,
                proxy_key=adv.source_node,
                forward_to_adapter=not already_forwarded,
            )

        unsub_node = manager.add_node_listener(_on_node)
        unsub_adv = manager.add_ble_adv_listener(_on_adv)
        self._mgr_unsubs.extend((unsub_node, unsub_adv))

        def _detach() -> None:
            if manager in self._attached_managers:
                self._attached_managers.remove(manager)
            if bound_tracked and getattr(manager, "_tracked_addrs", None) == self._tracked_addr_ints:
                with contextlib.suppress(Exception):
                    manager.set_tracked_addrs(None)
            for u in (unsub_node, unsub_adv):
                with contextlib.suppress(Exception):
                    u()
                if u in self._mgr_unsubs:
                    self._mgr_unsubs.remove(u)
            for nid in list(self._shared_nodes):
                self._unbind_shared_node(nid)

        return _detach
    def _bind_shared_node(self, manager: Any, node_id: str) -> None:
        # Stop any redundant standalone socket for this node.
        if node_id in self._tasks or node_id in self._proxy_gens:
            self._stop_proxy_task(node_id)
        self._shared_nodes.add(node_id)
        self._next_proxy_gen(node_id)
        self._clients[node_id] = SharedProxyAdapter(manager, node_id, self._handle_gatt_notify)
        self._refresh_proxy_aliases()
        self._remap_cached_proxy_sources()
        self.recheck_nearby_network_matches()
        self.elect_cluster_roles()
    def _unbind_shared_node(self, node_id: str) -> None:
        self._shared_nodes.discard(node_id)
        gen = self._proxy_gens.pop(node_id, None)
        adapter = self._clients.pop(node_id, None)
        if isinstance(adapter, SharedProxyAdapter):
            snap_rtt = _finite_float(adapter.rtt_ms)
            if snap_rtt is not None:
                self._health_seeds.setdefault(node_id, {})["rtt_ms"] = round(max(1.0, min(2000.0, snap_rtt)), 2)
            adapter.close_sync()
        lk = self._proxy_tx_locks.get(node_id)
        if lk is not None and not lk.locked():
            self._proxy_tx_locks.pop(node_id, None)
        self._clear_session(proxy_key=node_id, notify=True, expected_gen=gen)
        self._refresh_proxy_aliases()
        self.elect_cluster_roles()
    def coalesce_stagger_batch(
        self,
        items: Sequence[tuple[str, str, Any, str, str]],
        *,
        now_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        """Coalesce and stagger a burst of `(target_id, attr, val, lane, gw_key)` commands via Rust."""
        stagger: Any = getattr(self, "_stagger_q", None)
        if stagger is None:
            try:
                from unihome.core.native import get_native_core

                cls = getattr(get_native_core(), "BatchStaggerQueue", None)
                if not callable(cls):
                    return []
                stagger = cls()
                self._stagger_q = stagger
            except Exception:
                return []
        ts = int(now_ms if now_ms is not None else time.time() * 1000)
        for target_id, attr, value, lane, gw_key in items:
            stagger.enqueue(str(target_id), str(attr), json.dumps(value), str(lane), str(gw_key), ts)
        return json.loads(stagger.pop_ready_json(ts, len(items) + 16))
    def set_proxies(self, proxies: list[ProxyConfig]) -> None:
        """Configure standalone proxy endpoints (skips nodes already shared by ``EspHomeManager``)."""
        incoming = {
            p.key: p for p in proxies if p.enabled and p.host and p.key not in self._shared_nodes
        }
        removed = set(self._configs) - set(incoming)
        conn_modified = {
            k for k, cfg in incoming.items()
            if k in self._configs and self._configs[k].conn_sig() != cfg.conn_sig()
        }
        new_map: dict[str, ProxyConfig] = {}
        for k, cfg in incoming.items():
            existing = self._configs.get(k)
            new_map[k] = existing if existing is not None and existing == cfg else cfg
        self._configs = new_map
        if removed:
            for key in removed:
                lk = self._proxy_tx_locks.get(key)
                if lk is not None and not lk.locked():
                    self._proxy_tx_locks.pop(key, None)
            for ck in [k for k in self._candidates if k[0] in removed]:
                self._candidates.pop(ck, None)
            for bk in [k for k in self._cand_backoff if k[0] in removed]:
                self._cand_backoff.pop(bk, None)
            for pmap in self._device_proxy_rssi.values():
                for key in removed:
                    pmap.pop(key, None)
            for dkey, aff in list(self._device_affinity.items()):
                if aff.owner_proxy in removed:
                    self._device_affinity.pop(dkey, None)
                elif aff.backup_proxy in removed:
                    aff.backup_proxy = ""
        if self._health_seeds:
            for stale_seed in [k for k in self._health_seeds if k not in new_map and k not in self._shared_nodes]:
                self._health_seeds.pop(stale_seed, None)
        self._refresh_proxy_aliases()
        self._remap_cached_proxy_sources()
        if not self._running:
            return
        for key in removed | conn_modified:
            self._stop_proxy_task(key)
        for key, cfg in new_map.items():
            if key not in self._tasks or self._tasks[key].done():
                gen = self._next_proxy_gen(key)
                self._tasks[key] = asyncio.create_task(self._proxy_runner(cfg, gen), name=f"mesh-proxy-{key}")
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        if self._adv_unsub is None:
            self._adv_unsub = self.adapter.add_adv_listener(self._on_adapter_adv, relevant_only=True)
        if self._mesh_unsub is None:
            self._mesh_unsub = self.adapter.add_mesh_listener(self._on_decoded_mesh_message)
        for key, cfg in list(self._configs.items()):
            if key not in self._shared_nodes and (key not in self._tasks or self._tasks[key].done()):
                gen = self._next_proxy_gen(key)
                self._tasks[key] = asyncio.create_task(self._proxy_runner(cfg, gen), name=f"mesh-proxy-{key}")
        if self._manager_task is None or self._manager_task.done():
            self._manager_task = asyncio.create_task(self._gatt_manager_loop(), name="mesh-gatt-mgr")
    async def stop(self) -> None:
        self._running = False
        self._proxy_gens.clear()
        self._gatt_wake.set()
        for ev in self._proxy_disc_events.values():
            ev.set()
        self.correlator.cancel_all()
        for unsub in list(self._mgr_unsubs):
            with contextlib.suppress(Exception):
                unsub()
        self._mgr_unsubs.clear()
        self._attached_managers.clear()
        if self._adv_unsub is not None:
            with contextlib.suppress(Exception):
                self._adv_unsub()
            self._adv_unsub = None
        if self._mesh_unsub is not None:
            with contextlib.suppress(Exception):
                self._mesh_unsub()
            self._mesh_unsub = None
        mgr_and_bg: list[asyncio.Task[Any]] = []
        if self._manager_task is not None:
            self._manager_task.cancel()
            mgr_and_bg.append(self._manager_task)
            self._manager_task = None
        for t in list(self._bg_tasks):
            if not t.done():
                t.cancel()
            mgr_and_bg.append(t)
        self._bg_tasks.clear()
        if mgr_and_bg:
            await asyncio.gather(*mgr_and_bg, return_exceptions=True)
        old_sessions = self.active_sessions
        self._clear_session(notify=False)
        for sess in old_sessions:
            cl = self._clients.get(sess.proxy_key)
            if cl is not None and getattr(cl, "connected", False):
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(cl.ble_disconnect(sess.ble_addr_int), timeout=1.5)
        proxy_tasks: list[asyncio.Task[Any]] = []
        for key in list(self._tasks):
            t = self._tasks.pop(key, None)
            if t is not None and not t.done():
                t.cancel()
                proxy_tasks.append(t)
        if proxy_tasks:
            await asyncio.gather(*proxy_tasks, return_exceptions=True)
        for k, cl in self._clients.items():
            self._snapshot_client_rtt(k, cl)
        shared_adapters = [
            cl for nid in list(self._shared_nodes)
            if isinstance((cl := self._clients.get(nid)), SharedProxyAdapter)
        ]
        for nid in list(self._shared_nodes):
            self._unbind_shared_node(nid)
        clients = list(self._clients.values()) + shared_adapters
        self._clients.clear()
        self._shared_nodes.clear()
        if clients:
            await asyncio.gather(*(c.close() for c in clients), return_exceptions=True)
        self._session = None
    def _stop_proxy_task(self, key: str) -> None:
        old_gen = self._proxy_gens.pop(key, None)
        ev = self._proxy_disc_events.pop(key, None)
        if ev is not None:
            ev.set()
        t = self._tasks.pop(key, None)
        if t is not None and not t.done():
            t.cancel()
            self._bg_tasks.add(t)

            def _reap_stopped(done_t: asyncio.Task[Any]) -> None:
                self._bg_tasks.discard(done_t)
                if not done_t.cancelled():
                    with contextlib.suppress(BaseException):
                        done_t.exception()

            t.add_done_callback(_reap_stopped)
        client = self._clients.pop(key, None)
        if client is not None and not isinstance(client, SharedProxyAdapter):
            self._spawn_bg(client.close(), name=f"mesh-proxy-close-{key}")
        self._clear_session(proxy_key=key, notify=True, expected_gen=old_gen)
        self.elect_cluster_roles()
    def _build_client(self, cfg: ProxyConfig) -> EspHomeProxyClient:
        if self._client_factory is not None:
            return self._client_factory(cfg)
        return EspHomeProxyClient(
            cfg.host,
            cfg.port,
            noise_psk=cfg.noise_psk,
            name=cfg.key,
            on_raw_adv=lambda _pname, adv, k=cfg.key: self.ingest_advertisement(adv, proxy_key=k),
            on_gatt_notify=lambda _pname, addr, handle, data, k=cfg.key: self._handle_gatt_notify(k, addr, handle, data),
            on_disconnect=lambda _pname, _reason, k=cfg.key: self._handle_proxy_disconnect(k),
        )
