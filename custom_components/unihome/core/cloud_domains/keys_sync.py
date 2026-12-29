"""Central gateway certificates, BLE/Mesh key providers, incremental device sync, and scenes."""
from __future__ import annotations



import asyncio
import contextlib
import hashlib
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from unihome.net.jsonwire import loads as _json_loads

from ..cloud import (
    LoginError,
    _LOG,
    _LazyKeyProvider,
    _MISSING,
    _accepts_kw,
    _build_mesh_record,
    _close_obj,
    _collect_mesh_key_entries,
    _extract_dev_row,
    _extract_ele_num,
    _extract_mesh_key_hex,
    _extract_net_app_id_strs,
    _first_non_empty,
    _has_mesh_device_binding,
    _mesh_binding_tuple,
    _mesh_int,
    _mesh_iv_index,
    _mesh_network_id,
    _norm_mesh_key_id,
    _parse_ble_mesh_keys,
    _pick_mesh_key_entry,
    _row_protocol,
    _same_mesh_key_id,
    _unwrap_mesh_mapping,
    is_auth_error,
    snapshot_to_dict,
)


class CloudKeysSyncMixin:
    """MIPS central certificate lifecycle, BLE/Mesh key extraction, incremental sync, and scenes."""

    def central_cert(self) -> Any | None:
        c = self.data.get("central") or {}
        if not c.get("cert_pem") or not c.get("key_pem"):
            return None      # CA can come from options, local file, or TOFU pin via PinningCertProvider
        from unihome.transports.central_mips import CertBundle

        # the MQTT client id is the install id the CN was built from (never the CN)
        return CertBundle(ca_pem=str(c.get("ca_pem") or "").encode(), cert_pem=c["cert_pem"].encode(),
                          key_pem=c["key_pem"].encode(),
                          client_id=str(c.get("client_id") or self.client_id or ""))
    # -------------------------------------------------------- central cert renewal

    def central_cert_expires(self) -> float | None:
        pem = (self.data.get("central") or {}).get("cert_pem")
        cache = self._cert_exp_cache
        if cache is not None and cache[0] == pem:
            return cache[1]
        from unihome.transports.central_mips.renew import cert_not_after

        exp = cert_not_after(pem)
        self._cert_exp_cache = (pem, exp)
        return exp
    def _central_pem(self) -> str | None:
        c = self.data.get("central") or {}
        if not c.get("cert_pem"):
            return None
        if self.client_id:
            if not c.get("client_id") or c["client_id"] != self.client_id:
                return "-"   # issued for another or unknown install id: unreadable on purpose -> renew now
            cn = str(c.get("cn") or "")
            parts = cn.split(".")
            if len(parts) >= 4 and parts[0] == "mips" and len(parts[2]) == 40:
                expected = hashlib.sha1(self.client_id.encode("utf-8")).hexdigest()
                if parts[2].lower() != expected:
                    return "-"
        return c["cert_pem"]
    async def _issue_central(self, reason: str, *, _persist: bool = True) -> bool:
        from unihome.transports.cloud.account import issue_central_cert

        if self.api is None or not self.client_id:
            return False
        if getattr(self.api, "style", "oauth") != "oauth":
            return False
        uid = str(self.data.get("user_id") or "")
        if not uid:
            fn = getattr(self.api, "account_uid", None)
            uid = str(fn() if callable(fn) else "")
        if not uid:
            return False
        cert = await issue_central_cert(self.api, uid, self.client_id)
        if cert is None:
            return False
        old = self.data.get("central") or {}
        key = cert.key_pem.decode() if isinstance(cert.key_pem, bytes) else str(cert.key_pem)
        self.data["central"] = {"cn": cert.cn, "cert_pem": str(cert.cert_pem), "key_pem": key,
                                "ca_pem": str(old.get("ca_pem") or ""), "client_id": self.client_id}
        self._cert_exp_cache = None
        if _persist:
            await self._async_save_snapshot()
        return True
    def _cert_renewed(self) -> None:
        for cb in list(self.cert_listeners):
            try:
                cb()
            except Exception:
                _LOG.exception("central cert listener failed")
    def start_cert_renewal(self) -> None:
        """Renew the central cert < 3 days before expiry, or when the hub refuses it."""
        if not self._allow_session:
            return
        from unihome.transports.central_mips.renew import CertRenewer

        if self._renewer is None:
            self._renewer = CertRenewer(current=self._central_pem, issue=self._issue_central,
                                        on_renewed=self._cert_renewed)
        self._renewer.start()
    def report_auth_failure(self) -> bool:
        if self._renewer is None:
            return False
        return self._renewer.report_auth_failure()
    def key_entries(self) -> list[Any]:
        from unihome.ble.adapter import BleKeyInfo
        from unihome.ble.mibeacon import is_placeholder_bindkey
        from unihome.transports.cloud.api import is_ghost_cloud_did

        entries: dict[str, Any] = {}
        keys = self.data.get("bindkeys") or {}
        for row in self.data.get("devices") or ():
            did = str(row.get("did") or "")
            if not did or is_ghost_cloud_did(did):
                continue
            mac, key = row.get("mac"), keys.get(did)
            if not mac:
                continue
            if key and is_placeholder_bindkey(str(key)):
                key = ""
            try:
                mac_u = mac.upper()
                entries[mac_u] = BleKeyInfo.from_hex(mac, key or "", did=did,
                                                      model=row.get("model") or "",
                                                      name=row.get("name") or "")
            except ValueError:
                _LOG.debug("skipping malformed bindkey for one device")
        for mac, key in (self._manual_bindkeys() or {}).items():
            if is_placeholder_bindkey(key):
                continue
            try:
                mac_u = mac.upper()
                prev = entries.get(mac_u)
                kw = {"did": prev.did, "model": prev.model, "name": prev.name} if prev else {}
                entries[mac_u] = BleKeyInfo.from_hex(mac, key, **kw)
            except ValueError:
                _LOG.debug("skipping malformed manual bindkey")
        return list(entries.values())
    def _has_key_candidates(self) -> bool:
        if self.data.get("devices") or self.data.get("bindkeys"):
            return True
        return bool(self._manual_bindkeys())
    def _refresh_keys(self) -> None:
        if self._keys is not None:
            if not self._has_key_candidates() and getattr(self._keys, "_inner", _MISSING) is None:
                return
            self._keys.replace(self.key_entries())
    def key_provider(self) -> Any:
        if self._keys is None:
            self._keys = _LazyKeyProvider(self.key_entries, self._has_key_candidates)
            if self._has_key_candidates():
                self._keys._ensure()
        return self._keys
    # ---------------------------------------------------------------------- login

    def methods(self, region: str = "cn") -> list[str]:
        """Login methods the configured login manager offers (``qr`` always). Cached per region."""
        cache = self.__dict__.setdefault("_methods", {})
        key = (region, self._login_factory)
        if key in cache:
            return list(cache[key])
        try:
            mgr = self._login_factory(region, self.token_store)
            got = getattr(mgr, "methods", None)
            got = got() if callable(got) else got
        except Exception:
            got = None
        out = ["qr"]
        for m in got or ():
            if m in ("qr", "oauth") and m not in out:
                out.append(m)
        cache[key] = tuple(out)
        return out
    def bindkey_source(self, did: str) -> str | None:
        """``"cloud"`` / ``"mesh_cloud"`` when the account sync brought a BLE/Mesh key for ``did``. Never the key."""
        if (self.data.get("bindkeys") or {}).get(did):
            return "cloud"
        raw_mesh = self.data.get("ble_mesh_keys")
        if isinstance(raw_mesh, Mapping):
            entry = raw_mesh.get(did)
            if isinstance(entry, Mapping) and (
                entry.get("net_key") or entry.get("app_key") or entry.get("dev_key") or entry.get("pri_address")
            ):
                return "mesh_cloud"
        return None
    def tokens(self) -> dict[str, str]:
        """did -> miio token from the account sync (for the masked get_token service)."""
        from unihome.transports.cloud.api import is_ghost_cloud_did

        return {
            str(r["did"]): r["token"]
            for r in self.data.get("devices") or ()
            if r.get("did") and not is_ghost_cloud_did(str(r["did"])) and r.get("token")
        }
    def bindkeys(self) -> dict[str, str]:
        """did -> BLE bindkey from the account sync (for the masked get_bindkey service)."""
        from unihome.ble.mibeacon import is_placeholder_bindkey

        return {
            str(k): str(v)
            for k, v in (self.data.get("bindkeys") or {}).items()
            if v and not is_placeholder_bindkey(str(v))
        }
    def ble_mesh_keys(self) -> dict[str, dict[str, Any]]:
        """Return stored cloud BLE Mesh key material (``did -> {net_key, app_key, dev_key, ...}``)."""
        raw = self.data.get("ble_mesh_keys")
        if not isinstance(raw, Mapping):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for k, v in raw.items():
            if not isinstance(v, Mapping):
                continue
            rec = dict(v)
            for kf in ("net_key", "app_key", "dev_key"):
                if isinstance(rec.get(kf), Mapping):
                    khex = _extract_mesh_key_hex(rec[kf])
                    if khex:
                        rec[kf] = khex
                    else:
                        rec.pop(kf, None)
            if rec.get("net_key") and not rec.get("network_id"):
                nid = _mesh_network_id(rec["net_key"])
                if nid:
                    rec["network_id"] = nid
            if rec:
                out[str(k)] = rec
        return out
    async def async_sync_ble_mesh_keys(
        self,
        dids: Iterable[str] | None = None,
        *,
        _persist: bool = True,
        _target_data: dict[str, Any] | None = None,
        _api: Any = None,
    ) -> dict[str, Any]:
        """Sync BLE Mesh control keys from Xiaomi Cloud ``/v2/blemesh/*`` when available."""
        api_obj = self.api if _api is None else _api
        data_obj = self.data if _target_data is None else _target_data
        if api_obj is None:
            return {"ok": False, "reason": "not_logged_in", "count": 0, "dids": []}
        from unihome.ble.mibeacon import is_placeholder_bindkey as _is_ph_bk
        from unihome.transports.cloud.api import infer_device_protocol

        dev_by_did: dict[str, Mapping[str, Any]] = {
            str(r["did"]): r
            for r in (data_obj.get("devices") or ())
            if isinstance(r, Mapping) and r.get("did")
        }

        proto_by_did: dict[str, str] = {}

        def _row_proto(did: str, r: Mapping[str, Any]) -> str:
            proto = proto_by_did.get(did)
            if proto is None:
                proto = _row_protocol(r, infer_device_protocol)
                proto_by_did[did] = proto
            return proto

        wanted_dids: set[str] | None = None
        if dids is not None:
            norm_dids = [d for d in (str(x).strip() for x in dids) if d]
            wanted_dids = set(norm_dids)
            target_dids = [
                d
                for d in norm_dids
                if d not in dev_by_did or _row_proto(d, dev_by_did[d]) in ("mesh", "ble_mesh")
            ]
        else:
            target_dids = [
                did for did, r in dev_by_did.items() if _row_proto(did, r) in ("mesh", "ble_mesh")
            ]

        existing_bks = data_obj.get("bindkeys") or {}
        missing_ble = [
            did
            for did, r in dev_by_did.items()
            if (wanted_dids is None or did in wanted_dids)
            and (not existing_bks.get(did) or _is_ph_bk(str(existing_bks.get(did))))
            and _row_proto(did, r) == "ble"
        ]

        api_style = str(getattr(api_obj, "style", "") or "").lower()
        ctl_info_fn = getattr(api_obj, "blemesh_ctl_info", None)
        query_dev_fn = getattr(api_obj, "blemesh_query_dev", None)

        if not target_dids and not (wanted_dids is not None and missing_ble) and (
            dids is not None or (dev_by_did and not callable(ctl_info_fn) and api_style != "oauth")
        ):
            return {"ok": True, "count": 0, "dids": []}

        parsed: dict[str, dict[str, Any]] = {}
        extra_bindkeys: dict[str, str] = {}
        primary_err: Exception | None = None
        try:
            if (target_dids or dids is None) and callable(ctl_info_fn) and (callable(query_dev_fn) or not target_dids):
                parsed = await self._sync_ble_mesh_keys_v2(
                    target_dids,
                    dev_by_did,
                    ctl_info_fn=ctl_info_fn,
                    query_dev_fn=query_dev_fn,
                )

            if target_dids and not parsed:
                raw_body: Any = None
                custom_fn = getattr(api_obj, "ble_mesh_keys", None)
                if callable(custom_fn):
                    raw_body = await custom_fn(target_dids)
                elif callable(getattr(api_obj, "_call", None)):
                    payload: dict[str, Any] = {"dids": target_dids} if target_dids else {}
                    raw_body = await api_obj._call("/v2/blemesh/get_dev_mesh_ctl_info", payload)
                if raw_body is not None:
                    parsed = _parse_ble_mesh_keys(raw_body)
        except Exception as exc:
            primary_err = exc

        async def _gather_bks(
            bk_fn: Callable[[str], Awaitable[Any]],
            targets: Iterable[str],
        ) -> None:
            sem_bk = asyncio.Semaphore(4)

            async def _fetch_one(d: str) -> tuple[str, Any]:
                async with sem_bk:
                    try:
                        return d, await bk_fn(d)
                    except Exception:
                        return d, None

            for d, bk_val in await asyncio.gather(*(_fetch_one(d) for d in targets)):
                if isinstance(bk_val, str) and bk_val and not _is_ph_bk(bk_val):
                    extra_bindkeys[d] = bk_val

        if missing_ble and callable(direct_bk_fn := getattr(api_obj, "ble_bindkey", None)):
            await _gather_bks(direct_bk_fn, missing_ble)

        need_mesh_fallback = not parsed and (bool(target_dids) or dids is None)
        if need_mesh_fallback or (missing_ble and len(extra_bindkeys) < len(missing_ble)):
            leg_api = await self._open_sibling_legacy_api()
            if leg_api is not None:
                try:
                    l_ctl = getattr(leg_api, "blemesh_ctl_info", None)
                    l_qdev = getattr(leg_api, "blemesh_query_dev", None)
                    if need_mesh_fallback and callable(l_ctl) and (callable(l_qdev) or not target_dids):
                        parsed = await self._sync_ble_mesh_keys_v2(
                            target_dids,
                            dev_by_did,
                            ctl_info_fn=l_ctl,
                            query_dev_fn=l_qdev,
                            api_obj=leg_api,
                        )
                    l_bk_fn = getattr(leg_api, "ble_bindkey", None)
                    rem_ble = [d for d in missing_ble if d not in extra_bindkeys]
                    if rem_ble and callable(l_bk_fn):
                        await _gather_bks(l_bk_fn, rem_ble)
                    if parsed or extra_bindkeys:
                        primary_err = None
                except Exception as exc:
                    if primary_err is None:
                        primary_err = exc
                finally:
                    await _close_obj(leg_api)
            elif (
                primary_err is None
                and target_dids
                and not extra_bindkeys
                and not (callable(ctl_info_fn) and callable(query_dev_fn))
                and not callable(getattr(api_obj, "ble_mesh_keys", None))
                and not callable(getattr(api_obj, "_call", None))
            ):
                return {"ok": False, "reason": "unsupported_api", "count": 0, "dids": []}

        if not parsed and not extra_bindkeys:
            if api_style == "oauth":
                _LOG.debug("cloud blemesh key sync unavailable on OAuth session without QR/legacy fallback")
                return {"ok": False, "reason": "oauth_requires_qr", "count": 0, "dids": []}
            if primary_err is not None:
                if is_auth_error(primary_err):
                    self.report_auth_error(primary_err)
                _LOG.debug("cloud blemesh key sync skipped: %s", type(primary_err).__name__)
                return {"ok": False, "reason": type(primary_err).__name__, "count": 0, "dids": []}

        if parsed or extra_bindkeys:
            from unihome.ble.mibeacon import is_placeholder_bindkey

            def _apply_mesh_keys(target: dict[str, Any]) -> bool:
                changed = False
                bindkeys = target.get("bindkeys")
                if not isinstance(bindkeys, dict):
                    bindkeys = target["bindkeys"] = {}
                for did, bk in extra_bindkeys.items():
                    if not is_placeholder_bindkey(bk) and bindkeys.get(did) != bk:
                        bindkeys[did] = bk
                        changed = True
                for did, rec in parsed.items():
                    bk = rec.get("beaconkey")
                    if isinstance(bk, str) and bk and not is_placeholder_bindkey(bk):
                        if bindkeys.get(did) != bk:
                            bindkeys[did] = bk
                            changed = True
                raw_existing = target.get("ble_mesh_keys")
                existing: dict[str, dict[str, Any]] = (
                    {str(k): dict(v) for k, v in raw_existing.items() if isinstance(v, Mapping)}
                    if isinstance(raw_existing, Mapping)
                    else {}
                )
                for did, rec in parsed.items():
                    prev = existing.get(did)
                    if _has_mesh_device_binding(prev) and not _has_mesh_device_binding(rec):
                        continue
                    if prev != rec:
                        existing[did] = rec
                        changed = True
                if changed:
                    target["ble_mesh_keys"] = existing
                return changed

            if _target_data is None and data_obj is self.data:
                async with self._coord.commit_lock:
                    if not self._closed and not self._logged_out_marker and isinstance(self.data, dict):
                        if _apply_mesh_keys(self.data):
                            self._coord.snapshot_version += 1
                            if _persist:
                                await self._async_save_snapshot()
                            self._refresh_keys()
            else:
                if _apply_mesh_keys(data_obj) and _persist and data_obj is self.data:
                    await self._async_save_snapshot()
                    self._refresh_keys()
        out_dids = sorted(d for d in (set(parsed) | set(extra_bindkeys)) if not d.startswith("__"))
        return {"ok": True, "count": len(out_dids), "dids": out_dids}
    @staticmethod
    def _compute_removed_dids(old_dids: set[str], new_dids: set[str]) -> list[str]:
        """Return DIDs removed from the Xiaomi Cloud snapshot with an empty-response guard."""
        if not old_dids:
            return []
        if len(old_dids) >= 2 and not new_dids:
            return []
        return sorted(old_dids - new_dids)
    def consume_removed_dids(self) -> list[str]:
        """Return and clear pending removed DIDs detected during the latest full cloud sync."""
        out = list(getattr(self, "_pending_removed_dids", ()) or ())
        self._pending_removed_dids = []
        return out
    async def async_refresh_devices_incremental(
        self,
        *,
        refresh_mesh_dids: Iterable[str] = (),
        refresh_ble_dids: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Pull new cloud devices, rooms, BLE bindkeys, and BLE Mesh keys without renewing certs."""
        if self._closed or self.api is None or not self._allow_session:
            return {"ok": False, "reason": "not_logged_in", "added_dids": [], "removed_dids": [], "updated_keys": 0, "updated_key_dids": []}
        mesh_scope = tuple(sorted({str(d).strip() for d in refresh_mesh_dids if str(d).strip()}))
        ble_scope = (
            None
            if refresh_ble_dids is None
            else tuple(sorted({str(d).strip() for d in refresh_ble_dids if str(d).strip()}))
        )
        start_epoch = self._coord.session_epoch
        scope_key = (start_epoch, id(self.api), mesh_scope, ble_scope)
        existing = self._coord.inflight_inc.get(scope_key)
        if existing is not None and not existing.done():
            try:
                res = await asyncio.shield(existing)
            except asyncio.CancelledError:
                if existing.cancelled() and (self._closed or self._coord.session_epoch != start_epoch):
                    return {"ok": False, "reason": "session_invalidated", "added_dids": [], "removed_dids": [], "updated_keys": 0, "updated_key_dids": []}
                raise
            return {
                **res,
                "added_dids": list(res.get("added_dids") or ()),
                "removed_dids": list(res.get("removed_dids") or ()),
                "updated_key_dids": list(res.get("updated_key_dids") or ()),
            }
        task = asyncio.create_task(self._run_incremental_refresh_once(mesh_scope, ble_scope))
        self._coord.inflight_inc[scope_key] = task

        def _cleanup_inflight(done_task: asyncio.Task[dict[str, Any]]) -> None:
            if self._coord.inflight_inc.get(scope_key) is done_task:
                self._coord.inflight_inc.pop(scope_key, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_cleanup_inflight)
        try:
            res = await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled() and (self._closed or self._coord.session_epoch != start_epoch):
                return {"ok": False, "reason": "session_invalidated", "added_dids": [], "removed_dids": [], "updated_keys": 0, "updated_key_dids": []}
            raise
        return {
            **res,
            "added_dids": list(res.get("added_dids") or ()),
            "removed_dids": list(res.get("removed_dids") or ()),
            "updated_key_dids": list(res.get("updated_key_dids") or ()),
        }

    async def _run_incremental_refresh_once(
        self,
        mesh_scope: tuple[str, ...],
        ble_scope: tuple[str, ...] | None,
    ) -> dict[str, Any]:
        start_epoch = self._coord.session_epoch
        start_ver = self._coord.snapshot_version
        start_api = self.api
        base_data = self.data
        if self._closed or start_api is None or not self._allow_session:
            return {"ok": False, "reason": "not_logged_in", "added_dids": [], "removed_dids": [], "updated_keys": 0, "updated_key_dids": [], "updated_rooms": {}}
        old_tokens = {
            str(r["did"]): str(r.get("token") or "")
            for r in (base_data.get("devices") or ())
            if isinstance(r, Mapping) and r.get("did")
        }
        old_rooms = {
            str(r["did"]): str(r.get("room") or "").strip()
            for r in (base_data.get("devices") or ())
            if isinstance(r, Mapping) and r.get("did")
        }
        old_dids = set(old_tokens)
        old_bks = dict(base_data.get("bindkeys") or {})
        old_mesh = self.ble_mesh_keys()
        target_bk_dids = ble_scope if ble_scope is not None else (mesh_scope or None)
        try:
            sync_kw: dict[str, Any] = {"want_central_cert": False}
            if _accepts_kw(self._run_sync, "known_bindkeys"):
                sync_kw["known_bindkeys"] = old_bks
            if _accepts_kw(self._run_sync, "known_dids"):
                sync_kw["known_dids"] = old_dids
            if _accepts_kw(self._run_sync, "bindkey_dids"):
                sync_kw["bindkey_dids"] = target_bk_dids
            snap = await self._run_sync(
                start_api,
                str(base_data.get("region") or "cn"),
                **sync_kw,
            )
        except Exception as exc:
            if (
                not self._closed
                and self._coord.session_epoch == start_epoch
                and self.api is start_api
                and is_auth_error(exc)
            ):
                self.report_auth_error(exc)
            _LOG.debug("incremental cloud device refresh failed: %s", type(exc).__name__)
            return {"ok": False, "reason": type(exc).__name__, "added_dids": [], "removed_dids": [], "updated_keys": 0, "updated_key_dids": [], "updated_rooms": {}}

        if self._closed or self._coord.session_epoch != start_epoch or self.api is None or self.api is not start_api or not self._allow_session:
            return {"ok": False, "reason": "session_invalidated", "stale": True, "added_dids": [], "removed_dids": [], "updated_keys": 0, "updated_key_dids": [], "updated_rooms": {}}
        if self._coord.snapshot_version != start_ver:
            return {"ok": False, "reason": "stale_version", "stale": True, "added_dids": [], "removed_dids": [], "updated_keys": 0, "updated_key_dids": [], "updated_rooms": {}}

        merged = snapshot_to_dict(snap)
        old_uid = str(base_data.get("user_id") or "")
        new_uid = str(merged.get("user_id") or "")
        if not old_uid or not new_uid or old_uid == new_uid:
            self._merge_same_user(merged, base_data)
        new_dids = {
            str(r["did"])
            for r in (merged.get("devices") or ())
            if isinstance(r, Mapping) and r.get("did")
        }
        removed_dids = self._compute_removed_dids(old_dids, new_dids)
        updated_rooms: dict[str, dict[str, str]] = {}
        for r in merged.get("devices") or ():
            if not isinstance(r, Mapping) or not r.get("did"):
                continue
            rdid = str(r["did"])
            new_room = str(r.get("room") or "").strip()
            old_room = old_rooms.get(rdid, "")
            if new_room and new_room != old_room:
                updated_rooms[rdid] = {
                    "old_room": old_room,
                    "room": new_room,
                    "home": str(r.get("home") or "").strip(),
                }
        added_dids = [
            str(r["did"])
            for r in (merged.get("devices") or ())
            if isinstance(r, Mapping) and r.get("did") and str(r["did"]) not in old_dids
        ]
        new_bk_count = sum(
            1 for k, v in (merged.get("bindkeys") or {}).items() if v and old_bks.get(k) != v
        )
        sync_mesh_dids = sorted({*added_dids, *mesh_scope})
        mesh_keys_added = 0
        if sync_mesh_dids or not (merged.get("ble_mesh_keys") or {}):
            mesh_kw: dict[str, Any] = {"_persist": False}
            if _accepts_kw(self.async_sync_ble_mesh_keys, "_target_data"):
                mesh_kw["_target_data"] = merged
                if _accepts_kw(self.async_sync_ble_mesh_keys, "_api"):
                    mesh_kw["_api"] = start_api
                mres = await self.async_sync_ble_mesh_keys(sync_mesh_dids or None, **mesh_kw)
            else:
                # Backward-compatible path when a test monkeypatches async_sync_ble_mesh_keys.
                self.data = merged
                mres = await self.async_sync_ble_mesh_keys(sync_mesh_dids or None, **mesh_kw)
                if self.data is merged:
                    self.data = base_data
            mesh_keys_added = int(mres.get("count") or 0) if isinstance(mres, Mapping) else 0

        merged_mesh = merged.get("ble_mesh_keys") if isinstance(merged.get("ble_mesh_keys"), Mapping) else {}
        updated_key_dids: set[str] = {
            str(r["did"])
            for r in (merged.get("devices") or ())
            if isinstance(r, Mapping)
            and r.get("did")
            and str(r.get("token") or "")
            and old_tokens.get(str(r["did"])) != str(r.get("token") or "")
        }
        updated_key_dids.update(
            str(k)
            for k, v in (merged.get("bindkeys") or {}).items()
            if v and old_bks.get(k) != v
        )
        updated_key_dids.update(
            str(k)
            for k, v in merged_mesh.items()
            if isinstance(v, Mapping)
            and _mesh_binding_tuple(old_mesh.get(k)) != _mesh_binding_tuple(v)
            and _has_mesh_device_binding(v)
        )

        async with self._coord.commit_lock:
            if (
                self._closed
                or self._logged_out_marker
                or self._coord.session_epoch != start_epoch
                or self.api is None
                or self.api is not start_api
                or not self._allow_session
            ):
                return {"ok": False, "reason": "session_invalidated", "stale": True, "added_dids": [], "removed_dids": [], "updated_keys": 0, "updated_key_dids": [], "updated_rooms": {}}
            if self._coord.snapshot_version != start_ver:
                return {"ok": False, "reason": "stale_version", "stale": True, "added_dids": [], "removed_dids": [], "updated_keys": 0, "updated_key_dids": [], "updated_rooms": {}}
            self._cancel_pending_save()
            self._coord.snapshot_version += 1
            self.data = merged
            self._devices_cache = None
            self._dev_index_cache = None
            self._cert_exp_cache = None
            await self._async_save_snapshot()
            self._refresh_keys()
        return {
            "ok": True,
            "added_dids": added_dids,
            "removed_dids": removed_dids,
            "updated_keys": new_bk_count + mesh_keys_added,
            "updated_key_dids": sorted(updated_key_dids),
            "updated_rooms": updated_rooms,
            "total_devices": len(self.data.get("devices") or ()),
        }
    async def _open_sibling_legacy_api(self) -> Any | None:
        """Return a temporary LegacyApi from ``unihome.cloud_legacy_token`` or ``unihome.video_xiaomi_token``."""
        import pathlib

        cur_uid = str(self.data.get("user_id") or "").strip()
        region = str(self.data.get("region") or "cn")

        def _accept_tok(tok: Any) -> dict[str, Any] | None:
            if not isinstance(tok, Mapping) or tok.get("kind") != "legacy":
                return None
            tok_uid = str(tok.get("user_id") or tok.get("c_user_id") or "").strip()
            if cur_uid and tok_uid and tok_uid != cur_uid:
                return None
            return dict(tok)

        chosen_tok: dict[str, Any] | None = None
        leg_store = getattr(self, "_legacy_token_store", None)
        if leg_store is not None:
            with contextlib.suppress(Exception):
                chosen_tok = _accept_tok(await leg_store.load())

        if chosen_tok is None:
            cand_paths: list[pathlib.Path] = []
            for fname in ("unihome.cloud_legacy_token", "unihome.video_xiaomi_token"):
                if self.hass is not None:
                    with contextlib.suppress(Exception):
                        cand_paths.append(pathlib.Path(self.hass.config.path(".storage", fname)))
                snap_path = getattr(getattr(self, "_snap_store", None), "path", None)
                if snap_path:
                    cand_paths.append(pathlib.Path(str(snap_path)).parent / fname)

            def _read_tok(p: pathlib.Path) -> str | None:
                return p.read_text(encoding="utf-8") if p.is_file() else None

            for p in cand_paths:
                try:
                    raw_txt = await asyncio.to_thread(_read_tok, p)
                    if not raw_txt:
                        continue
                    raw_obj = _json_loads(raw_txt)
                except Exception:
                    continue
                chosen_tok = _accept_tok(raw_obj.get("data") if isinstance(raw_obj, Mapping) else None)
                if chosen_tok is not None:
                    break

        if chosen_tok is None:
            return None
        try:
            from unihome.transports.cloud import CloudEndpoints, LegacyApi, LegacyAuth, MemoryTokenStore

            return LegacyApi(LegacyAuth(CloudEndpoints.for_region(region), MemoryTokenStore(chosen_tok)))
        except Exception:
            return None
    async def _sync_ble_mesh_keys_v2(
        self,
        target_dids: list[str],
        dev_by_did: Mapping[str, Mapping[str, Any]],
        *,
        ctl_info_fn: Callable[..., Awaitable[Any]],
        query_dev_fn: Callable[..., Awaitable[Any]] | None,
        api_obj: Any = None,
    ) -> dict[str, dict[str, Any]]:
        """Resolve family keys, per-device mesh keys, and model element counts via ``/v2/blemesh/*``."""
        from collections import Counter

        ctl_raw: Any = None
        try:
            ctl_raw = await ctl_info_fn()
        except Exception as exc:
            if is_auth_error(exc):
                raise
            _LOG.debug("blemesh_ctl_info failed: %s", type(exc).__name__)

        ctl_map = _unwrap_mesh_mapping(ctl_raw)
        pn_obj = ctl_map.get("primary_netkey")
        ca_obj = ctl_map.get("ctl_appkey")
        net_entries = _collect_mesh_key_entries(
            ctl_map,
            ("net_keys", "netkey_list", "list", "keys", "ctl_netkey"),
            primary_obj=pn_obj,
            id_fields=("id", "netkey_id", "net_id", "net_index"),
        )
        app_entries = _collect_mesh_key_entries(
            ctl_map,
            ("app_keys", "appkey_list", "list", "keys", "ctl_appkey"),
            primary_obj=ca_obj,
            id_fields=("id", "appkey_id", "app_id", "app_index"),
            bind_field="bind_id",
        )
        family_net_key = (
            _extract_mesh_key_hex(pn_obj)
            or _extract_mesh_key_hex(_first_non_empty(ctl_map, "net_key", "netkey"))
            or (net_entries[0][1] if net_entries else None)
        )
        family_app_key = (
            _extract_mesh_key_hex(ca_obj)
            or _extract_mesh_key_hex(_first_non_empty(ctl_map, "app_key", "appkey"))
            or (app_entries[0][1] if app_entries else None)
        )
        family_iv_index = _mesh_iv_index(ctl_map.get("iv_index"))
        if family_iv_index is None and isinstance(pn_obj, Mapping):
            family_iv_index = _mesh_iv_index(pn_obj.get("iv_index"))
        if family_iv_index is None:
            family_iv_index = next((iv for _, _, _, iv in net_entries if iv is not None), None)
        ctl_net_id = _norm_mesh_key_id(
            (_first_non_empty(pn_obj, "id", "netkey_id", "net_id", "net_index") if isinstance(pn_obj, Mapping) else None)
            or _first_non_empty(ctl_map, "netkey_id", "net_id", "net_index")
            or (net_entries[0][0] if net_entries else "")
        )
        if not ctl_net_id and family_net_key:
            ctl_net_id = "0"
        ctl_app_id = _norm_mesh_key_id(
            (_first_non_empty(ca_obj, "id", "appkey_id", "app_id", "app_index") if isinstance(ca_obj, Mapping) else None)
            or _first_non_empty(ctl_map, "appkey_id", "app_id", "app_index")
            or (app_entries[0][0] if app_entries else "")
        )
        if not ctl_app_id and family_app_key:
            ctl_app_id = "0"

        sem = asyncio.Semaphore(4)

        async def _fetch_dev(did: str) -> tuple[str, Mapping[str, Any] | None]:
            if not callable(query_dev_fn):
                return did, None
            async with sem:
                try:
                    res = await query_dev_fn(did)
                except Exception as exc:
                    if is_auth_error(exc):
                        raise
                    _LOG.debug("blemesh_query_dev failed for %s: %s", did, type(exc).__name__)
                    return did, None
                return did, _extract_dev_row(res, did)

        dev_rows: dict[str, Mapping[str, Any]] = {}
        if target_dids and callable(query_dev_fn):
            dev_results = await asyncio.gather(*(_fetch_dev(d) for d in target_dids))
            dev_rows = {did: row for did, row in dev_results if isinstance(row, Mapping)}

        if not dev_rows and not family_net_key and not family_app_key:
            return {}

        # Vote (net_id, app_id) across owned devices (falling back to all devices if none distinguished).
        owned_rows = [
            (did, row)
            for did, row in dev_rows.items()
            if not (drow := dev_by_did.get(did) or {}).get("owner") and not drow.get("is_share")
        ] or list(dev_rows.items())
        votes: Counter[tuple[str, str]] = Counter()
        for _did, row in owned_rows:
            for pair in _extract_net_app_id_strs(row):
                votes[pair] += 1
        voted_net_id = ""
        voted_app_id = ""
        if votes:
            voted_net_id, voted_app_id = votes.most_common(1)[0][0]

        api_ref = api_obj if api_obj is not None else self.api
        netkey_get_fn = getattr(api_ref, "blemesh_ctl_netkey_get", None)
        need_net_pick = (not family_net_key) or (bool(voted_net_id) and not _same_mesh_key_id(voted_net_id, ctl_net_id))
        if need_net_pick:
            chosen_n = _pick_mesh_key_entry(net_entries, voted_net_id) if net_entries else None
            if (chosen_n is None or (voted_net_id and not _same_mesh_key_id(chosen_n[0], voted_net_id))) and callable(netkey_get_fn):
                try:
                    nk_res = await netkey_get_fn()
                except Exception as exc:
                    if is_auth_error(exc):
                        raise
                    _LOG.debug("blemesh_ctl_netkey_get failed: %s", type(exc).__name__)
                else:
                    fetched_n = _collect_mesh_key_entries(
                        nk_res,
                        ("netkey_list", "net_keys", "list", "keys", "ctl_netkey"),
                        id_fields=("netkey_id", "net_id", "id", "index"),
                    )
                    if fetched_n:
                        net_entries = [*net_entries, *fetched_n]
                        chosen_n = _pick_mesh_key_entry(net_entries, voted_net_id)
            if chosen_n is not None:
                if chosen_n[1]:
                    family_net_key = chosen_n[1]
                if chosen_n[0]:
                    ctl_net_id = chosen_n[0]
                if family_iv_index is None and chosen_n[3] is not None:
                    family_iv_index = chosen_n[3]

        appkey_get_fn = getattr(api_ref, "blemesh_ctl_appkey_get", None)
        need_app_pick = (not family_app_key) or (bool(voted_app_id) and not _same_mesh_key_id(voted_app_id, ctl_app_id))
        if need_app_pick:
            chosen_a = _pick_mesh_key_entry(
                app_entries,
                voted_app_id,
                fallback_bind_id=voted_net_id or ctl_net_id,
            ) if app_entries else None
            if (
                chosen_a is None
                or (voted_app_id and not _same_mesh_key_id(chosen_a[0], voted_app_id))
            ) and callable(appkey_get_fn):
                try:
                    ak_res = await appkey_get_fn()
                except Exception as exc:
                    if is_auth_error(exc):
                        raise
                    _LOG.debug("blemesh_ctl_appkey_get failed: %s", type(exc).__name__)
                else:
                    fetched_a = _collect_mesh_key_entries(
                        ak_res,
                        ("appkey_list", "app_keys", "list", "keys", "ctl_appkey"),
                        id_fields=("appkey_id", "app_id", "id", "index"),
                        bind_field="bind_id",
                    )
                    if fetched_a:
                        app_entries = [*app_entries, *fetched_a]
                        chosen_a = _pick_mesh_key_entry(
                            app_entries,
                            voted_app_id,
                            fallback_bind_id=voted_net_id or ctl_net_id,
                        )
            if chosen_a is not None and chosen_a[1]:
                family_app_key = chosen_a[1]

        ele_by_pdid: dict[int, int] = {}
        query_model_fn = getattr(api_ref, "blemesh_query_model", None)
        pdids = sorted({
            p
            for row in dev_rows.values()
            if (p := _mesh_int(row.get("pdid"))) is not None and p > 0
        })
        if callable(query_model_fn) and pdids:
            async def _fetch_model(pdid: int) -> tuple[int, int | None]:
                async with sem:
                    try:
                        m_res = await query_model_fn(pdid)
                    except Exception as exc:
                        if is_auth_error(exc):
                            raise
                        _LOG.debug("blemesh_query_model(%s) failed: %s", pdid, type(exc).__name__)
                        return pdid, None
                    return pdid, _extract_ele_num(m_res)

            ele_by_pdid = {
                pdid: ele_num
                for pdid, ele_num in await asyncio.gather(*(_fetch_model(p) for p in pdids))
                if ele_num is not None
            }

        from unihome.ble.mibeacon import is_placeholder_bindkey as _is_ph_bk

        parsed: dict[str, dict[str, Any]] = {}
        for did in target_dids:
            row = dev_rows.get(did)
            if row is None and not (family_net_key or family_app_key):
                continue
            rec = _build_mesh_record(
                row,
                default_net_key=family_net_key,
                default_app_key=family_app_key,
                default_iv_index=family_iv_index,
                ele_by_pdid=ele_by_pdid,
                is_placeholder_bk=_is_ph_bk,
                coerce_ints=True,
            )
            if rec:
                parsed[did] = rec
        if not parsed and family_net_key and family_app_key:
            fam_rec = _build_mesh_record(
                None,
                default_net_key=family_net_key,
                default_app_key=family_app_key,
                default_iv_index=family_iv_index,
                is_placeholder_bk=_is_ph_bk,
                coerce_ints=True,
            )
            if fam_rec:
                parsed["__family__"] = fam_rec
        return parsed
    def scenes(self) -> list[dict[str, str]]:
        """Manual Mi Home scenes stored from the last account sync."""
        out: list[dict[str, str]] = []
        for row in self.data.get("scenes") or ():
            if not isinstance(row, Mapping):
                continue
            sid = str(row.get("id") or "").strip()
            name = str(row.get("name") or "").strip()
            if sid and name:
                out.append({
                    "id": sid,
                    "name": name,
                    "home_id": str(row.get("home_id") or "").strip(),
                    "icon": str(row.get("icon") or "").strip(),
                })
        return out
    async def async_run_scene(
        self, scene_id: str, *, home_id: str = "", rt: Any = None
    ) -> dict[str, Any]:
        """Trigger a manual Mi Home scene via local Central Hub first, then cloud / sibling RC4 API.

        A tier is only skipped when its failure proves the scene did not run; a timeout or other
        unknown outcome stops here so one click never triggers the scene twice."""
        from unihome.transports.base import AmbiguousTransportError, TransportError
        from unihome.transports.cloud.api import CloudError, _scene_variant_rejected

        if rt is not None:
            for tr in getattr(getattr(rt, "stack", None), "transports", None) or ():
                if str(getattr(getattr(tr, "kind", None), "value", getattr(tr, "kind", ""))) != "central_mips":
                    continue
                if not bool(getattr(getattr(tr, "health", None), "connected", False)):
                    continue
                tr_run = getattr(tr, "run_scene", None)
                if callable(tr_run):
                    try:
                        loc_res = await tr_run(scene_id)
                    except asyncio.CancelledError:
                        raise
                    except Exception as loc_exc:
                        # Non-ambiguous TransportError = not connected / never published / not on hub.
                        if isinstance(loc_exc, TransportError) and not isinstance(loc_exc, AmbiguousTransportError):
                            continue
                        raise LoginError(
                            f"scene run failed: local hub {type(loc_exc).__name__} (outcome unknown, not retried)"
                        ) from loc_exc
                    if isinstance(loc_res, Mapping) and loc_res.get("code") == 0:
                        return dict(loc_res)

        if self.api is None:
            raise LoginError("not logged in to the Xiaomi cloud")
        fn = getattr(self.api, "run_scene", None)
        if not callable(fn):
            raise LoginError("this cloud login does not support Mi Home scenes")
        try:
            res = await fn(scene_id, home_id=home_id)
            return res if isinstance(res, dict) else {"result": res}
        except Exception as exc:
            if is_auth_error(exc):
                self.report_auth_error(exc)
                raise LoginError(f"scene run failed: {type(exc).__name__}") from exc
            # Sibling RC4 API only when the cloud surely did not run it: a business code, or the
            # OAuth gateway refusing scenes (403/404). Timeout / connection / 5xx may have run it.
            definite = isinstance(exc, CloudError) and (
                _scene_variant_rejected(exc) or getattr(exc, "status", None) in (403, 404)
            )
            leg_api = await self._open_sibling_legacy_api() if definite else None
            if leg_api is not None:
                try:
                    leg_res = await leg_api.run_scene(scene_id, home_id=home_id)
                    return leg_res if isinstance(leg_res, dict) else {"result": leg_res}
                except Exception:
                    pass
                finally:
                    await _close_obj(leg_api)
            status = getattr(exc, "status", None)
            code = getattr(exc, "code", None)
            if getattr(self.api, "style", "") == "oauth" and status in (403, 404):
                raise LoginError(
                    "scene run failed: CloudError (OAuth 通道不支持云端场景触发，请在 UniHome 云账号页补充一次「米家扫码登录」或连接本地中枢网关)"
                ) from exc
            detail = f" (code={code})" if code is not None else (f" (HTTP {status})" if status is not None else "")
            raise LoginError(f"scene run failed: {type(exc).__name__}{detail}") from exc
