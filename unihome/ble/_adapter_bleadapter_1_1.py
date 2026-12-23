# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'adapter' == '__init__' else _il.import_module('.adapter', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _BleAdapterSplitMixin1:
    __slots__ = ()

    # ---- devices -----------------------------------------------------------

    def _resolve(
        self,
        mac: str,
        *,
        plain: bool,
        allow_plain_unknown: bool | None = None,
        default_name: str = "",
        default_model: str = "",
    ) -> _Dev | None:
        dev = self._devs.get(mac)
        if dev is not None:
            self._devs.move_to_end(mac)
            return dev
        info = self.keys.lookup(mac)
        if info is None:
            allow = self.settings.accept_unknown_plain if allow_plain_unknown is None else allow_plain_unknown
            if not (plain and allow):
                self.stats["unknown_device"] += 1
                return None
            info = BleKeyInfo(mac=mac, model=default_model, name=default_name)
        return self._add(info)
    def _inc_did_ref(self, did: str) -> None:
        self._did_counts[did] = self._did_counts.get(did, 0) + 1
        self._by_did.add(did)
    def _dec_did_ref(self, did: str) -> None:
        rem = self._did_counts.get(did, 0) - 1
        if rem <= 0:
            self._did_counts.pop(did, None)
            self._by_did.discard(did)
        else:
            self._did_counts[did] = rem
    def _add(self, info: BleKeyInfo) -> _Dev:
        mac = normalize_mac(info.mac)
        prev_dev = self._devs.pop(mac, None)
        if prev_dev is not None:
            self._dec_did_ref(prev_dev.did)
        while len(self._devs) >= _MAX_DEVS:
            old_mac = next((m for m, d in self._devs.items() if d.key is None), next(iter(self._devs)))
            old_dev = self._devs.pop(old_mac)
            old_u64 = int(old_mac.replace(":", ""), 16)
            self._devs_u64.pop(old_u64, None)
            self._registered_keys.pop(old_u64, None)
            if self._unreg_key_fn is not None:
                self._unreg_key_fn(old_u64)
            elif self._unpin_dev_fn is not None:
                self._unpin_dev_fn(old_u64)
            self._dec_did_ref(old_dev.did)
            old_hub = hub_node_id(old_dev.hub_did or old_dev.did)
            if self._by_hub_node.get(old_hub) == old_mac:
                self._by_hub_node.pop(old_hub, None)
        win = max(2, self.settings.dedup_window)
        dev = _Dev(
            mac=mac, did=info.did or f"ble_{mac.replace(':', '').lower()}", model=info.model,
            name=info.name, key=info.bindkey, hub_did=info.hub_did,
            recent=deque(maxlen=win),
            proxy_obs=OrderedDict(self._proxy_obs.pop(mac, ())),
        )
        mac_u64 = int(mac.replace(":", ""), 16)
        self._devs[mac] = dev
        self._devs_u64[mac_u64] = dev
        self._inc_did_ref(dev.did)
        self._by_hub_node[hub_node_id(dev.hub_did or dev.did)] = mac
        if info.bindkey:
            key_b = bytes(info.bindkey)
            reg_entry = (key_b, win)
            if self._registered_keys.get(mac_u64) != reg_entry:
                if self._reg_key_fn is not None:
                    self._reg_key_fn(mac_u64, key_b, win)
                self._registered_keys[mac_u64] = reg_entry
            self._unknown_seen.pop(mac, None)
        else:
            if mac_u64 in self._registered_keys:
                self._registered_keys.pop(mac_u64, None)
                if self._unreg_key_fn is not None:
                    self._unreg_key_fn(mac_u64)
            if info.did and self._pin_dev_fn is not None:
                self._pin_dev_fn(mac_u64)
        self._sync_tracked_macs()
        return dev
    def _refresh_dev_from_keys(
        self,
        dev: _Dev,
        *,
        force_key: bool = False,
        fresh: BleKeyInfo | None = None,
    ) -> _Dev:
        """Refresh a cached ``_Dev`` when ``keys`` gains a bindkey, rotated key, or real cloud DID."""
        info = fresh if fresh is not None else self.keys.lookup(dev.mac)
        if info is None:
            if force_key and dev.key:
                mac_u64 = int(dev.mac.replace(":", ""), 16)
                dev.key = None
                self._registered_keys.pop(mac_u64, None)
                if self._unreg_key_fn is not None:
                    self._unreg_key_fn(mac_u64)
            return dev
        new_key = info.bindkey
        if not new_key and dev.key and force_key:
            mac_u64 = int(dev.mac.replace(":", ""), 16)
            dev.key = None
            self._registered_keys.pop(mac_u64, None)
            if self._unreg_key_fn is not None:
                self._unreg_key_fn(mac_u64)
        if new_key and (force_key or not dev.key) and new_key != dev.key:
            if self._inv_dev_fn is not None:
                self._inv_dev_fn(int(dev.mac.replace(":", ""), 16))
            return self._add(info)
        if dev.did.startswith("ble_") and info.did and info.did != dev.did:
            old_did = dev.did
            old_hub = hub_node_id(dev.hub_did or old_did)
            dev.did = info.did
            if info.model:
                dev.model = info.model
            if info.name:
                dev.name = info.name
            if info.hub_did:
                dev.hub_did = info.hub_did
            dev._eid_convs = None
            self._dec_did_ref(old_did)
            self._inc_did_ref(dev.did)
            if self._by_hub_node.get(old_hub) == dev.mac:
                self._by_hub_node.pop(old_hub, None)
            self._by_hub_node[hub_node_id(dev.hub_did or dev.did)] = dev.mac
            if info.bindkey:
                self._unknown_seen.pop(dev.mac, None)
            if self._pin_dev_fn is not None:
                self._pin_dev_fn(int(dev.mac.replace(":", ""), 16))
        return dev
    def forget_cache(self) -> None:
        """Drop resolved devices while retaining recent proxy RSSI observations."""
        for mac, dev in self._devs.items():
            if dev.proxy_obs:
                if mac not in self._proxy_obs and len(self._proxy_obs) >= _MAX_DEVS:
                    self._proxy_obs.popitem(last=False)
                self._proxy_obs[mac] = OrderedDict(dev.proxy_obs)
        self._devs.clear()
        self._devs_u64.clear()
        self._by_did.clear()
        self._did_counts.clear()
        self._by_hub_node.clear()
        self._avail_published.clear()
        self._last_heard_did.clear()
        self._registered_keys.clear()
        if self._clear_keys_fn is not None:
            self._clear_keys_fn()
        self._sync_tracked_macs()
    def add_mesh_listener(self, cb: Callable[[meshmod.MeshMessage, str], None]) -> Callable[[], None]:
        """Register callback invoked for each decoded :class:`MeshMessage` with ``source_node``."""
        self._mesh_listeners.append(cb)
        return lambda: self._mesh_listeners.remove(cb) if cb in self._mesh_listeners else None
    def _compute_mesh_macs(self) -> frozenset[str]:
        macs: set[str] = set()
        for node in self._mesh_nodes.values():
            raw = getattr(node, "mac", "")
            if raw:
                nmac = try_normalize_mac(raw)
                if nmac:
                    macs.add(nmac.upper())
        self._cached_mesh_macs = frozenset(macs)
        self._cached_mesh_nodes_obj = self._mesh_nodes
        self._cached_mesh_nodes_len = len(self._mesh_nodes)
        return self._cached_mesh_macs
    def _sync_tracked_macs(self) -> None:
        mesh_u64 = {int(m.replace(":", ""), 16) for m in self._cached_mesh_macs}
        tracked = frozenset(self._devs_u64) | mesh_u64
        if tracked == self._cached_tracked_macs_u64:
            return
        self._cached_tracked_macs_u64 = tracked
        if self._set_tracked_macs_fn is not None:
            self._set_tracked_macs_fn(tracked)
    def tracked_macs_u64(self) -> frozenset[int]:
        """Return cached tracked BLE + Mesh MAC integers."""
        return self._cached_tracked_macs_u64
    def mesh_macs(self) -> frozenset[str]:
        """Return normalized uppercase MAC addresses for all registered Mesh nodes."""
        if (
            self._cached_mesh_nodes_obj is self._mesh_nodes
            and len(self._mesh_nodes) == self._cached_mesh_nodes_len
        ):
            return self._cached_mesh_macs
        return self._compute_mesh_macs()
    def add_mesh_nodes_listener(self, cb: Callable[[frozenset[str]], None]) -> Callable[[], None]:
        """Register callback invoked with normalized Mesh MACs whenever ``set_mesh`` runs."""
        self._mesh_nodes_listeners.append(cb)
        return lambda: self._mesh_nodes_listeners.remove(cb) if cb in self._mesh_nodes_listeners else None
    def add_adv_listener(
        self,
        cb: Callable[[Advertisement], None],
        *,
        relevant_only: bool = False,
    ) -> Callable[[], None]:
        """Register callback invoked for each ingested :class:`Advertisement`."""
        entry = (cb, bool(relevant_only))
        self._adv_listeners.append(entry)
        return lambda: self._adv_listeners.remove(entry) if entry in self._adv_listeners else None
    def _can_prefilter_adv(self) -> bool:
        if not self._adv_listeners:
            return True
        for _, rel in self._adv_listeners:
            if not rel:
                return False
        return True
    def _record_proxy_obs(
        self,
        key: str,
        source_node: str,
        rssi: int | None,
        ttl: int = 0,
        now: float | None = None,
        *,
        won_dedup: bool = False,
        table: dict[str, ProxyObs] | None = None,
    ) -> None:
        if not source_node:
            return
        ts = time.monotonic() if now is None else now
        rval = int(rssi) if rssi is not None else -75
        if table is None:
            table = self._proxy_obs.get(key)
            if table is None:
                if len(self._proxy_obs) >= _MAX_DEVS:
                    self._proxy_obs.popitem(last=False)
                table = OrderedDict()
                self._proxy_obs[key] = table
            else:
                self._proxy_obs.move_to_end(key)
        obs = table.get(source_node)
        if obs is None:
            if len(table) >= _MAX_PROXIES_PER_DEV:
                if isinstance(table, OrderedDict):
                    table.popitem(last=False)
                else:
                    oldest = min(table.items(), key=lambda kv: kv[1].last_seen)[0]
                    del table[oldest]
            table[source_node] = ProxyObs(
                rssi_ewma=float(rval),
                last_rssi=rval,
                ttl=ttl,
                last_seen=ts,
                pkt_count=1,
                dedup_wins=1 if won_dedup else 0,
            )
            return
        if isinstance(table, OrderedDict):
            table.move_to_end(source_node)
        obs.rssi_ewma = (1.0 - _RSSI_EWMA_ALPHA) * obs.rssi_ewma + _RSSI_EWMA_ALPHA * float(rval)
        obs.last_rssi = rval
        if ttl > obs.ttl:
            obs.ttl = ttl
        obs.last_seen = ts
        obs.pkt_count += 1
        if won_dedup:
            obs.dedup_wins += 1
    def _obs_map_for(self, mac_or_did: str) -> dict[str, ProxyObs] | None:
        key = str(mac_or_did or "").strip()
        if not key:
            return None
        norm = try_normalize_mac(key)
        for cand in (norm, key):
            if not cand:
                continue
            dev = self._devs.get(cand)
            if dev is not None:
                return dev.proxy_obs
            obs = self._proxy_obs.get(cand)
            if obs is not None:
                return obs
        mapped_mac = self._by_hub_node.get(hub_node_id(key))
        if mapped_mac and mapped_mac in self._devs:
            return self._devs[mapped_mac].proxy_obs
        return None
    def proxy_observations(self, mac_or_did: str) -> dict[str, ProxyObs]:
        """Return per-proxy RSSI/TTL observations for a MAC address or device id."""
        return dict(self._obs_map_for(mac_or_did) or {})
    def _proxy_num(self, source_node: str) -> int:
        if not source_node:
            return 0
        pid = self._proxy_id_map.get(source_node)
        if pid is None:
            pid = ((len(self._proxy_id_rev) - 1) % 65534) + 1
            if pid == len(self._proxy_id_rev):
                self._proxy_id_rev.append(source_node)
            else:
                self._proxy_id_rev[pid] = source_node
            self._proxy_id_map[source_node] = pid
        return pid
    def proxy_observations_for(self, mac_or_did: str) -> dict[str, dict[str, Any]]:
        """Return JSON-safe proxy RSSI summary (combining ``ProxyObs`` and Rust EMA)."""
        out: dict[str, dict[str, Any]] = {}
        for node, obs in self.proxy_observations(mac_or_did).items():
            out[node] = {
                "rssi_ewma": round(float(obs.rssi_ewma), 1),
                "last_rssi": int(obs.last_rssi),
                "pkt_count": int(obs.pkt_count),
                "dedup_wins": int(obs.dedup_wins),
            }
        return out
    def rust_engine_stats(self) -> dict[str, Any]:
        """Return deduplication & RSSI statistics from the Rust ``BleMeshEngine``."""
        return dict(self._rust_engine.stats())
    def best_proxy(self, mac_or_did: str, *, max_age_s: float = 60.0) -> tuple[str, ProxyObs] | None:
        """Return the highest-EWMA-RSSI fresh proxy observation for *mac_or_did*."""
        obs_map = self._obs_map_for(mac_or_did)
        if not obs_map:
            return None
        cutoff = time.monotonic() - max(0.0, float(max_age_s))
        best: tuple[str, ProxyObs] | None = None
        for k, o in obs_map.items():
            if o.last_seen >= cutoff and (best is None or o.rssi_ewma > best[1].rssi_ewma):
                best = (k, o)
        return best
    def _upsert_unknown_rec(
        self,
        *,
        mac: str,
        pdid: int,
        is_mesh: bool,
        unprovisioned: bool,
        encrypted: bool,
        rssi: int,
        source_node: str,
        now: float,
        reason: str,
    ) -> None:
        if not mac:
            return
        norm = try_normalize_mac(mac)
        mac = norm if norm else mac.strip().upper()
        if not mac:
            return
        if source_node:
            self._record_proxy_obs(mac, source_node, rssi, now=now)
        if unprovisioned:
            self._unprov_seen_ts.pop(mac, None)
            if len(self._unprov_seen_ts) >= _MAX_UNKNOWN_SEEN:
                self._unprov_seen_ts.popitem(last=False)
            self._unprov_seen_ts[mac] = now
        rec = self._unknown_seen.get(mac)
        if rec is None:
            if len(self._unknown_seen) >= _MAX_UNKNOWN_SEEN:
                self._unknown_seen.popitem(last=False)
            rec = _UnknownRec(
                mac=mac,
                pdid=int(pdid or 0),
                is_mesh=bool(is_mesh),
                unprovisioned=bool(unprovisioned),
                encrypted=bool(encrypted),
                rssi=int(rssi),
                source_node=str(source_node or ""),
                reason=reason,
                first_seen=now,
                last_seen=now,
            )
            self._unknown_seen[mac] = rec
        else:
            self._unknown_seen.move_to_end(mac)
            rec.pdid = int(pdid or rec.pdid or 0)
            rec.is_mesh = bool(is_mesh) or rec.is_mesh
            rec.unprovisioned = bool(unprovisioned)
            rec.encrypted = bool(encrypted)
            rec.rssi = int(rssi)
            if source_node:
                rec.source_node = str(source_node)
            rec.reason = reason
            rec.last_seen = now
            rec.pkt_count += 1
        cb = self.on_unknown_device
        if cb is not None and (now - rec.notified_at) >= 30.0:
            rec.notified_at = now
            with contextlib.suppress(Exception):
                cb(rec.to_dict())
    def _record_unknown_frame(
        self,
        frame: Any,
        rssi: int,
        source_node: str,
        now: float,
        *,
        reason: str,
    ) -> None:
        self._upsert_unknown_rec(
            mac=str(getattr(frame, "mac", "") or "").strip().upper(),
            pdid=int(getattr(frame, "product_id", 0) or 0),
            is_mesh=bool(getattr(frame, "is_mesh", False)),
            unprovisioned=bool(getattr(frame, "mesh_unprovisioned", False)),
            encrypted=bool(getattr(frame, "encrypted", False)),
            rssi=rssi,
            source_node=source_node,
            now=now,
            reason=reason,
        )
    def _record_unprovisioned_adv(
        self,
        mac: str,
        pdid: int,
        rssi: int,
        source_node: str,
        now: float,
    ) -> None:
        self._upsert_unknown_rec(
            mac=mac,
            pdid=pdid,
            is_mesh=True,
            unprovisioned=True,
            encrypted=False,
            rssi=rssi,
            source_node=source_node,
            now=now,
            reason="mesh_unprovisioned",
        )
    def unknown_candidates(self, *, max_age_s: float = 600.0) -> list[dict[str, Any]]:
        """Return recently heard unknown/unprovisioned MiBeacon & SIG Mesh devices sorted by recency."""
        now = time.monotonic()
        cutoff = now - max(0.0, float(max_age_s))
        out: list[dict[str, Any]] = []
        for rec in self._unknown_seen.values():
            if rec.last_seen < cutoff:
                continue
            mac = rec.mac
            enc = rec.encrypted
            unprov = rec.unprovisioned
            dev = self._devs.get(mac)
            ki = self.keys.lookup(mac)
            was_known = bool(dev is not None or ki is not None)
            if not unprov:
                if dev is not None and (dev.key or not enc):
                    continue
                if ki is not None and (ki.bindkey or not enc):
                    continue
            row = rec.to_dict()
            row["was_known"] = was_known
            row["age_s"] = round(max(0.0, now - rec.last_seen), 1)
            bp = self.best_proxy(mac, max_age_s=max_age_s)
            if bp is not None:
                row["best_proxy"] = bp[0]
                row["rssi_ewma"] = round(bp[1].rssi_ewma, 1)
            else:
                row["best_proxy"] = rec.source_node
                row["rssi_ewma"] = float(rec.rssi)
            out.append(row)
        out.sort(key=lambda r: float(r.get("last_seen", 0.0)), reverse=True)
        return out
    def _note_registered_seen(self, mac: str, now: float) -> None:
        nmac = try_normalize_mac(mac) if mac else ""
        if not nmac:
            return
        self._unprov_seen_ts.pop(nmac, None)
        self._registered_seen.pop(nmac, None)
        if len(self._registered_seen) >= _MAX_DEVS:
            self._registered_seen.popitem(last=False)
        self._registered_seen[nmac] = now
        rec = self._unknown_seen.get(nmac)
        if rec is not None and rec.unprovisioned:
            rec.unprovisioned = False
            rec.reason = "registered_seen"
            rec.last_seen = now
        cb = getattr(self, "on_provisioned_device", None)
        if cb is not None:
            with contextlib.suppress(Exception):
                cb(nmac)
    def has_fresh_registered(self, mac: str, *, max_age_s: float = 120.0) -> bool:
        """Return True when *mac* showed ``registered=1``, ``0x1828``, or decrypted auth newer than unprov beacons."""
        nmac = try_normalize_mac(mac) if mac else ""
        if not nmac:
            return False
        reg_ts = self._registered_seen.get(nmac)
        if reg_ts is None:
            return False
        if (time.monotonic() - reg_ts) > max(0.0, float(max_age_s)):
            return False
        unprov_ts = self._unprov_seen_ts.get(nmac, -1.0)
        return reg_ts >= unprov_ts
    async def list_devices(self) -> list[DeviceInfo]:
        return [
            DeviceInfo(did=d.did, model=d.model, name=d.name or d.did, mac=d.mac, protocol="ble")
            for d in self._devs.values()
        ]
    def can_reach(self, did: str) -> bool:
        return did in self._by_did
    # ---- ingestion ---------------------------------------------------------

    def _accept_v4_counter(self, dev: _Dev, cnt: int, now: float) -> bool:
        """Wrap-safe 64-bit sliding replay window for multi-proxy MiBeacon v4/v5."""
        (
            accepted,
            did_reset,
            dev.max_cnt,
            dev.cnt_mask,
            dev.last_seen,
            dev.reboot_cnt,
            dev.reboot_hits,
        ) = _advance_u32_window(
            dev.max_cnt, dev.cnt_mask, dev.last_seen, dev.reboot_cnt, dev.reboot_hits, cnt, now
        )
        if did_reset:
            dev.recent.clear()
            if dev.auth_payloads is not None:
                dev.auth_payloads.clear()
        return accepted
    def _accept_bthome_counter(self, dev: _Dev, cnt: int, now: float) -> bool:
        """Wrap-safe 64-bit sliding replay window for encrypted BTHome v1/v2."""
        (
            accepted,
            did_reset,
            dev.bt_max_cnt,
            dev.bt_cnt_mask,
            dev.bt_last_seen,
            dev.bt_reboot_cnt,
            dev.bt_reboot_hits,
        ) = _advance_u32_window(
            dev.bt_max_cnt, dev.bt_cnt_mask, dev.bt_last_seen, dev.bt_reboot_cnt, dev.bt_reboot_hits, cnt, now
        )
        if did_reset:
            dev.recent.clear()
        return accepted
    def _record_duplicate(self, dev: _Dev, source_node: str, rssi: int, now: float) -> int:
        if source_node:
            self._record_proxy_obs(dev.mac, source_node, rssi, now=now, won_dedup=False, table=dev.proxy_obs)
        self.stats["duplicate"] += 1
        return 0
