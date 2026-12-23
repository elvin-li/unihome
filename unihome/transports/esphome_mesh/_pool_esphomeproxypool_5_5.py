# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'pool' == '__init__' else _il.import_module('.pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyPoolSplitMixin5:
    __slots__ = ()

    async def _dispatch_adv_tx(
        self,
        net_pdus: list[bytes],
        *,
        target_did: str = "",
        target_mac: str = "",
        retry_attempt: int = 0,
        repeats: int = 1,
    ) -> str | None:
        adv_targets = self._select_adv_tx_clients(
            target_did=target_did, target_mac=target_mac, retry_attempt=retry_attempt
        )
        if not adv_targets:
            return None
        n_rep = max(1, int(repeats))

        async def _send_one_adv(pk: str, cl: Any, delay_s: float = 0.0) -> str | None:
            try:
                if delay_s > 0.0:
                    await asyncio.sleep(delay_s)
                ok_any = False
                for _ in range(n_rep):
                    if len(net_pdus) == 1:
                        if await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdus[0]), timeout=4.0):
                            ok_any = True
                    elif isinstance(cl, (EspHomeProxyClient, SharedProxyAdapter)):
                        if await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdus), timeout=4.0):
                            ok_any = True
                    else:
                        for net_pdu in net_pdus:
                            if await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdu), timeout=4.0):
                                ok_any = True
                if ok_any:
                    self._health_for(pk).record_adv_tx(True)
                    return pk
                self._health_for(pk).record_adv_tx(False)
                return None
            except Exception as exc:
                self._health_for(pk).record_adv_tx(False)
                self._breaker_for(pk).record_failure()
                _LOG.debug("ADV TX failed on %s: %s", pk, exc)
                return None

        tdid = target_did.strip()
        if len(adv_targets) == 1:
            hit = await _send_one_adv(*adv_targets[0])
            if hit is not None:
                if tdid:
                    _put_lru(self._last_tx_proxy, tdid, (hit, "adv_0x2a"), 512)
                self.mesh_tx_total += len(net_pdus)
                return f"adv_0x2a({hit})"
            return None

        tasks = [
            asyncio.create_task(_send_one_adv(k, c, idx * _CO_TX_STAGGER_S))
            for idx, (k, c) in enumerate(adv_targets)
        ]
        pending: set[asyncio.Task[str | None]] = set(tasks)
        adv_nodes: list[str] = []
        try:
            while pending and not adv_nodes:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    with contextlib.suppress(BaseException):
                        res = t.result()
                        if res is not None:
                            adv_nodes.append(res)
        except asyncio.CancelledError:
            for t in pending:
                t.cancel()
            if pending:
                with contextlib.suppress(BaseException):
                    await asyncio.gather(*pending, return_exceptions=True)
            raise
        if pending:
            async def _drain_stragglers(rem: set[asyncio.Task[str | None]]) -> None:
                try:
                    await asyncio.gather(*rem, return_exceptions=True)
                except asyncio.CancelledError:
                    for t in rem:
                        if not t.done():
                            t.cancel()
                    with contextlib.suppress(BaseException):
                        await asyncio.gather(*rem, return_exceptions=True)
                    raise

            self._spawn_bg(_drain_stragglers(pending), name="adv-tx-straggler")
        if adv_nodes:
            if tdid:
                _put_lru(self._last_tx_proxy, tdid, (adv_nodes[0], "adv_0x2a"), 512)
            self.mesh_tx_total += len(net_pdus)
            return f"adv_0x2a({','.join(adv_nodes)})"
        return None
    async def send_mesh_pdus_detailed(
        self,
        net_pdus: list[bytes],
        *,
        prefer_adv_fallback: bool = True,
        repeats: int = 1,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> tuple[bool, str, str]:
        """Transmit encrypted Mesh Network PDUs via ``0x1828`` GATT Proxy or ``0x2A`` ADV-TX."""
        if not net_pdus:
            return False, "none", "empty mesh PDU list"

        tdid = target_did.strip()
        eff_prefer_bearer = prefer_bearer
        if not eff_prefer_bearer and tdid:
            aff = self._device_affinity.get(tdid)
            if aff is not None and aff.preferred_bearer:
                now = time.monotonic()
                ts = max(aff.assigned_at, aff.last_ack_at)
                if ts <= 0.0 or (now - ts) <= _AFFINITY_STALE_S:
                    owner_pk = aff.owner_proxy
                    owner_ok = True
                    if owner_pk:
                        cl = self._clients.get(owner_pk)
                        br = self._breakers.get(owner_pk)
                        owner_ok = (cl is None or bool(getattr(cl, "connected", False))) and (
                            br is None or br.state is not BreakerState.OPEN
                        )
                        if owner_ok and aff.preferred_bearer == "adv_0x2a" and cl is not None:
                            owner_ok = bool(getattr(cl, "supports_adv_tx", False))
                    if owner_ok:
                        eff_prefer_bearer = aff.preferred_bearer

        async def _try_gatt_tx() -> tuple[str, str] | None:
            failed_cand: tuple[str, str] | None = None
            single_pdu = net_pdus[0] if len(net_pdus) == 1 else None

            async def _attempt_sessions(*, primary: bool) -> tuple[str, str] | None:
                nonlocal failed_cand
                for sess, client in self._select_ordered_gatt_sessions(target_did=tdid, target_mac=target_mac):
                    failed_write = False
                    async with self._proxy_tx_lock(sess.proxy_key):
                        if self._sessions.get(sess.proxy_key) is not sess and self._session is not sess:
                            continue
                        try:
                            chunks = (
                                meshmod.sar_encode(meshmod.PROXY_MSG_NETWORK, single_pdu, mtu=sess.mtu)
                                if single_pdu is not None
                                else [
                                    chunk
                                    for net_pdu in net_pdus
                                    for chunk in meshmod.sar_encode(
                                        meshmod.PROXY_MSG_NETWORK, net_pdu, mtu=sess.mtu
                                    )
                                ]
                            )
                            await _write_gatt_chunks_paced(
                                client, sess.ble_addr_int, sess.handle_data_in, chunks
                            )
                            sess.last_tx_at = time.monotonic()
                            self.mesh_tx_total += len(net_pdus)
                            self._health_for(sess.proxy_key).record_gatt_tx(True)
                            if tdid:
                                _put_lru(self._last_tx_proxy, tdid, (sess.proxy_key, "gatt_proxy"), 512)
                            return "gatt_proxy", f"gatt_proxy({sess.proxy_key}->{sess.ble_mac})"
                        except Exception as exc:
                            failed_write = True
                            self.last_gatt_error = (
                                f"GATT write failed: {exc}" if primary else f"GATT failover write failed: {exc}"
                            )
                            self._health_for(sess.proxy_key).record_gatt_tx(False)
                            if primary:
                                self._breaker_for(sess.proxy_key).record_failure()
                                failed_cand = (sess.proxy_key, sess.ble_mac)
                            self._clear_session(proxy_key=sess.proxy_key, notify=True)
                            self._record_cand_failure(sess.proxy_key, sess.ble_mac)
                    if failed_write and getattr(client, "connected", False) and hasattr(client, "ble_disconnect"):
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(client.ble_disconnect(sess.ble_addr_int), timeout=2.0)
                return None

            hit = await _attempt_sessions(primary=True)
            if hit is not None:
                return hit
            if failed_cand is not None:
                if prefer_adv_fallback and self.has_adv_tx:
                    self._gatt_wake.set()
                    return None
                alt = self.select_best_candidate(ignore_backoff=False, exclude=failed_cand)
                if alt is not None and await self.connect_gatt_candidate(alt, timeout=4.0):
                    return await _attempt_sessions(primary=False)
            elif (
                not self.has_active_gatt
                and self.state.keys_ready
                and not self.external_gatt_active()
            ):
                if prefer_adv_fallback and self.has_adv_tx:
                    self._gatt_wake.set()
                    return None
                if not self._candidates and self._nearby_proxies:
                    self.recheck_nearby_network_matches()
                cand = self.select_best_candidate(ignore_backoff=False, prefer_mac=target_mac)
                if cand is not None and await self.connect_gatt_candidate(cand, timeout=6.0):
                    return await _attempt_sessions(primary=False)
            return None

        if eff_prefer_bearer == "adv_0x2a" and prefer_adv_fallback and self.has_adv_tx:
            adv_detail = await self._dispatch_adv_tx(
                net_pdus,
                target_did=tdid,
                target_mac=target_mac,
                retry_attempt=retry_attempt,
                repeats=repeats,
            )
            if adv_detail is not None:
                return True, "adv_0x2a", adv_detail
            gatt_res = await _try_gatt_tx()
            if gatt_res is not None:
                return True, gatt_res[0], gatt_res[1]
        else:
            gatt_res = await _try_gatt_tx()
            if gatt_res is not None:
                return True, gatt_res[0], gatt_res[1]
            if prefer_adv_fallback:
                adv_detail = await self._dispatch_adv_tx(
                    net_pdus,
                    target_did=tdid,
                    target_mac=target_mac,
                    retry_attempt=retry_attempt,
                    repeats=repeats,
                )
                if adv_detail is not None:
                    return True, "adv_0x2a", adv_detail

        return False, "none", "no active 0x1828 GATT proxy or 0x2A ADV-TX node"
    async def send_mesh_pdus(
        self,
        net_pdus: list[bytes],
        *,
        prefer_adv_fallback: bool = True,
        repeats: int = 1,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> bool:
        ok, _bearer, _detail = await self.send_mesh_pdus_detailed(
            net_pdus,
            prefer_adv_fallback=prefer_adv_fallback,
            repeats=repeats,
            target_did=target_did,
            target_mac=target_mac,
            prefer_bearer=prefer_bearer,
            retry_attempt=retry_attempt,
        )
        return ok
