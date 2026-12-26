"""OAuth webhook lifecycle, QR/password login flows, token renewal, and graceful teardown."""
from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from ...const import DOMAIN
from ..cloud import (
    LoginError,
    MAX_ACTIVE_LOGINS,
    MAX_DONE_LOGINS,
    _LOG,
    _accepts_kw,
    _close_obj,
    _extract_oauth_webhook_id,
    _oauth_callback_html,
    is_auth_error,
    prune_stale_device_keys,
    snapshot_to_dict,
)


class CloudAuthOAuthMixin:
    """Interactive login flows, OAuth callbacks, credential renewal, and account teardown."""

    def _unregister_oauth_webhook(self, flow_id: str) -> None:
        wid = self._oauth_webhooks.pop(flow_id, "")
        if not wid or self.hass is None:
            return
        try:
            from homeassistant.components.webhook import async_unregister

            async_unregister(self.hass, wid)
        except Exception:
            pass

    def _register_oauth_webhook(self, flow_id: str, auth_url: str) -> None:
        wid = _extract_oauth_webhook_id(auth_url)
        if not wid or self.hass is None:
            return
        try:
            from aiohttp import web
            from homeassistant.components.webhook import async_register, async_unregister
        except Exception:
            return

        async def _handle(_hass: Any, _wid: str, request: Any) -> Any:
            q = getattr(request, "query", None) or {}
            code = str(q.get("code") or "").strip()
            st_param = str(q.get("state") or "").strip()
            if not code or not st_param:
                return web.Response(
                    text=_oauth_callback_html(False, "missing code or state"),
                    content_type="text/html",
                    charset="utf-8",
                )
            res = await self.async_oauth_submit(flow_id, code, state=st_param)
            ok = res.get("state") == "done"
            if ok and callable(self.on_oauth_webhook_done):
                try:
                    self.on_oauth_webhook_done()
                except Exception:
                    _LOG.debug("oauth webhook post-login hook failed", exc_info=True)
            return web.Response(
                text=_oauth_callback_html(ok, str(res.get("error") or "")),
                content_type="text/html",
                charset="utf-8",
            )

        try:
            async_unregister(self.hass, wid)
            async_register(
                self.hass,
                DOMAIN,
                "UniHome Xiaomi OAuth2 callback",
                wid,
                _handle,
                allowed_methods=("GET",),
            )
            self._oauth_webhooks[flow_id] = wid
        except Exception:
            _LOG.debug("could not register OAuth callback webhook", exc_info=True)

    @staticmethod
    def _merge_same_user(merged: dict[str, Any], old_data: Mapping[str, Any]) -> None:
        raw_central = old_data.get("central")
        old_central = dict(raw_central) if isinstance(raw_central, Mapping) else {}
        if old_central:
            if (
                isinstance(merged.get("central"), dict)
                and not merged["central"].get("ca_pem")
                and old_central.get("ca_pem")
            ):
                merged["central"]["ca_pem"] = old_central["ca_pem"]
            elif not merged.get("central") and old_central.get("cert_pem") and old_central.get("key_pem"):
                merged["central"] = old_central
        fresh_keys: set[str] = set()
        if isinstance(merged.get("bindkeys"), Mapping):
            fresh_keys.update(str(k) for k in merged["bindkeys"])
        if isinstance(merged.get("ble_mesh_keys"), Mapping):
            fresh_keys.update(str(k) for k in merged["ble_mesh_keys"])
        old_bindkeys = old_data.get("bindkeys")
        if isinstance(old_bindkeys, Mapping) and old_bindkeys:
            merged["bindkeys"] = {**old_bindkeys, **(merged.get("bindkeys") or {})}
        old_mesh_keys = old_data.get("ble_mesh_keys")
        if not merged.get("ble_mesh_keys") and isinstance(old_mesh_keys, Mapping) and old_mesh_keys:
            merged["ble_mesh_keys"] = {
                str(k): dict(v) for k, v in old_mesh_keys.items() if isinstance(v, Mapping)
            }
        if not merged.get("scenes") and isinstance(old_data.get("scenes"), list) and old_data["scenes"]:
            merged["scenes"] = list(old_data["scenes"])
        raw_overrides = old_data.get("room_overrides")
        overrides: dict[str, dict[str, str]] = (
            {
                str(k): {"room": str(v.get("room") or ""), "home": str(v.get("home") or "")}
                for k, v in raw_overrides.items()
                if isinstance(v, Mapping) and v.get("room")
            }
            if isinstance(raw_overrides, Mapping)
            else {}
        )
        old_devs = {
            str(r["did"]): r
            for r in (old_data.get("devices") or ())
            if isinstance(r, Mapping) and r.get("did")
        }
        if old_devs or overrides:
            for row in merged.get("devices") or ():
                if not isinstance(row, dict):
                    continue
                rdid = str(row.get("did") or "")
                prev = old_devs.get(rdid)
                if prev:
                    for field in ("ip", "mac", "token"):
                        if not row.get(field) and prev.get(field):
                            row[field] = prev[field]
                if row.get("room"):
                    overrides.pop(rdid, None)
                elif rdid in overrides:
                    row["room"] = overrides[rdid]["room"]
                    if not row.get("home") and overrides[rdid]["home"]:
                        row["home"] = overrides[rdid]["home"]
        if overrides and merged.get("devices"):
            present_dids = {
                str(r.get("did") or "")
                for r in merged["devices"]
                if isinstance(r, Mapping) and r.get("did")
            }
            if present_dids:
                overrides = {k: v for k, v in overrides.items() if k in present_dids}
        if overrides:
            merged["room_overrides"] = overrides
        prune_stale_device_keys(merged, keep_keys=fresh_keys)

    async def _gc_logins(self) -> None:
        for fid, (mgr, _region) in list(self._logins.items()):
            gc = getattr(mgr, "_gc", None)
            if callable(gc):
                try:
                    await gc()
                except Exception:
                    continue
            flows = getattr(mgr, "_flows", None)
            if not isinstance(flows, Mapping):
                continue
            flow_obj = flows.get(fid)
            if flow_obj is None or getattr(flow_obj, "state", None) == "expired":
                self._unregister_oauth_webhook(fid)
                self._logins.pop(fid, None)
                await _close_obj(mgr)

    async def _drop_login(self, flow_id: str) -> None:
        self._unregister_oauth_webhook(flow_id)
        entry = self._logins.pop(flow_id, None)
        if entry is not None:
            await _close_obj(entry[0])

    async def async_login_cancel(self, flow_id: str) -> None:
        self._unregister_oauth_webhook(flow_id)
        entry = self._logins.pop(flow_id, None)
        if entry is not None:
            mgr, _ = entry
            cancel = getattr(mgr, "cancel", None)
            if callable(cancel):
                with contextlib.suppress(Exception):
                    await cancel(flow_id)
            await _close_obj(mgr)

    async def async_login_start(self, region: str, method: str = "qr") -> dict[str, Any]:
        if method not in self.methods(region):
            raise LoginError(f"{method} login is not available")
        await self._gc_logins()
        if method == "oauth" and getattr(self, "_legacy_token_store", None) is not None:
            with contextlib.suppress(Exception):
                cur_tok = await self.token_store.load()
                if isinstance(cur_tok, Mapping) and cur_tok.get("kind") == "legacy":
                    await self._legacy_token_store.save(dict(cur_tok))
        mgr = self._login_factory(region, self.token_store)
        try:
            start = await mgr.start(method)
        except Exception as exc:
            await _close_obj(mgr)
            raise LoginError(f"{method} login could not start: {type(exc).__name__}") from exc
        if start.flow_id in self._logins:
            await self._drop_login(start.flow_id)
        while len(self._logins) >= MAX_ACTIVE_LOGINS:
            await self._drop_login(next(iter(self._logins)))
        self._logins[start.flow_id] = (mgr, region)
        if method == "oauth":
            self._register_oauth_webhook(start.flow_id, getattr(start, "url", "") or "")
        qr_url = getattr(start, "qr_image_url", "") or ""
        qr = qr_url
        if qr_url and self._fetch_qr is not None:
            try:
                qr = await self._fetch_qr(qr_url) or qr_url
            except Exception:
                qr = qr_url
        return {"flow_id": start.flow_id, "method": method, "url": start.url,
                "qr_image_url": qr if method == "qr" else "",
                "expires_in": getattr(start, "expires_in", 0)}

    async def _finalize_login(
        self,
        flow_id: str,
        method: str,
        mgr: Any,
        region: str,
        *,
        mint_client_id: bool = False,
    ) -> dict[str, Any]:
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._syncing[flow_id] = (method, fut)
        self._unregister_oauth_webhook(flow_id)
        self._logins.pop(flow_id, None)
        res: dict[str, Any] = {"flow_id": flow_id, "method": method, "state": "error", "error": "account sync failed"}
        try:
            api = mgr.take_api(flow_id)
            await _close_obj(mgr)
            if mint_client_id and not self.client_id:
                from unihome.transports.cloud.account import new_client_id

                self.client_id = new_client_id()
            raw_central = self.data.get("central")
            old_central = dict(raw_central) if isinstance(raw_central, Mapping) else {}
            old_uid = str(self.data.get("user_id") or "")
            old_dids = {
                str(r["did"])
                for r in (self.data.get("devices") or ())
                if isinstance(r, Mapping) and r.get("did")
            }
            try:
                snap = await self._run_sync(api, region)
            except Exception as exc:
                await _close_obj(api)
                _LOG.warning("%s account sync failed: %s", method, type(exc).__name__)
                res = {
                    "flow_id": flow_id,
                    "method": method,
                    "state": "error",
                    "error": f"account sync failed: {type(exc).__name__}",
                }
                return res
            merged = snapshot_to_dict(snap)
            new_uid = str(merged.get("user_id") or "")
            same_user = not old_uid or not new_uid or old_uid == new_uid
            removed_dids: list[str] = []
            if same_user:
                self._merge_same_user(merged, self.data)
                new_dids = {
                    str(r["did"])
                    for r in (merged.get("devices") or ())
                    if isinstance(r, Mapping) and r.get("did")
                }
                removed_dids = self._compute_removed_dids(old_dids, new_dids)
                if (
                    old_central.get("client_id")
                    and not self.client_id
                    and merged.get("central") == old_central
                ):
                    self.client_id = str(old_central["client_id"])
            if (
                getattr(api, "style", "") == "legacy"
                or (not merged.get("ble_mesh_keys") and callable(getattr(api, "blemesh_ctl_info", None)))
            ):
                try:
                    await asyncio.wait_for(
                        self.async_sync_ble_mesh_keys(_persist=False, _target_data=merged, _api=api),
                        timeout=30.0,
                    )
                except Exception as err:
                    _LOG.debug("post-login ble_mesh_keys sync skipped: %s", err)
            if getattr(api, "style", "") == "legacy" and getattr(self, "_legacy_token_store", None) is not None:
                with contextlib.suppress(Exception):
                    cur_tok = await self.token_store.load()
                    if isinstance(cur_tok, Mapping) and cur_tok.get("kind") == "legacy":
                        await self._legacy_token_store.save(dict(cur_tok))
            elif getattr(api, "style", "") == "oauth" and not merged.get("scenes"):
                leg_scene_api = await self._open_sibling_legacy_api()
                if leg_scene_api is not None:
                    try:
                        from unihome.transports.cloud.account import _parse_scenes

                        seen_sc: dict[str, dict[str, str]] = {}
                        hids = [str(h.get("id") or "") for h in (merged.get("homes") or ()) if isinstance(h, Mapping) and h.get("id")] or [None]
                        for hid in hids:
                            raw_sc = await leg_scene_api.list_scenes(hid)
                            for sc in _parse_scenes(raw_sc, default_home_id=hid or ""):
                                seen_sc.setdefault(sc.id, {"id": sc.id, "name": sc.name, "home_id": sc.home_id, "icon": sc.icon})
                        if seen_sc:
                            merged["scenes"] = list(seen_sc.values())
                    except Exception as sc_err:
                        _LOG.debug("post-oauth sibling legacy scene sync skipped: %s", type(sc_err).__name__)
                    finally:
                        await _close_obj(leg_scene_api)
            await self._commit_snapshot(merged, new_api=api, allow_session=True)
            if removed_dids:
                self._pending_removed_dids = removed_dids
            res = {"flow_id": flow_id, "method": method, "state": "done", "error": ""}
            while len(self._done) >= MAX_DONE_LOGINS:
                self._done.pop(next(iter(self._done)))
            self._done[flow_id] = res
            _LOG.info(
                "%s login done: %d device(s), central_cert=%s",
                method,
                len(self.data["devices"]),
                bool(self.data.get("central")),
            )
            return res
        finally:
            self._syncing.pop(flow_id, None)
            if not fut.done():
                fut.set_result(res)

    async def async_login_poll(self, flow_id: str) -> dict[str, Any]:
        """``{flow_id, method, state, error}`` with state ``pending|done|error|expired``."""
        if flow_id in self._done:
            return self._done[flow_id]
        if flow_id in self._syncing:
            return {"flow_id": flow_id, "method": self._syncing[flow_id][0], "state": "pending", "error": ""}
        await self._gc_logins()
        entry = self._logins.get(flow_id)
        if entry is None:
            return {"flow_id": flow_id, "method": "", "state": "expired", "error": "unknown or expired login"}
        mgr, region = entry
        st = await mgr.poll(flow_id)
        if flow_id in self._done:
            return self._done[flow_id]
        method = str(getattr(st, "method", "") or "qr")
        if flow_id in self._syncing:
            return {"flow_id": flow_id, "method": method, "state": "pending", "error": ""}
        if st.state == "pending":
            return {"flow_id": flow_id, "method": method, "state": "pending", "error": ""}
        if st.state != "done":
            self._unregister_oauth_webhook(flow_id)
            self._logins.pop(flow_id, None)
            await _close_obj(mgr)
            state = st.state if st.state in ("expired", "error") else "error"
            return {"flow_id": flow_id, "method": method, "state": state, "error": str(st.error or st.state)[:200]}
        if flow_id not in self._logins:
            return {"flow_id": flow_id, "method": "", "state": "expired", "error": "unknown or expired login"}
        return await self._finalize_login(flow_id, method, mgr, region)

    @staticmethod
    def _parse_oauth_input(code_or_url: str, state: str = "") -> tuple[str, str]:
        raw = str(code_or_url or "").strip().strip("'\"")
        parsed_state = str(state or "").strip()
        if "http://" in raw or "https://" in raw:
            m = re.search(r"https?://[^\s'\"<>]+", raw)
            if m:
                raw = m.group(0)
        if "code=" in raw:
            from urllib.parse import parse_qs, urlsplit

            parts = urlsplit(raw)
            q_str = parts.query
            if "code=" not in q_str and "code=" in parts.fragment:
                q_str = parts.fragment.split("?", 1)[-1]
            if not q_str:
                q_str = raw.lstrip("?")
            qs = parse_qs(q_str)
            code = str((qs.get("code") or [""])[0]).strip()
            if not parsed_state:
                parsed_state = str((qs.get("state") or [""])[0]).strip()
            return code, parsed_state
        if "://" in raw:
            return "", parsed_state
        return raw, parsed_state

    async def async_oauth_submit(self, flow_id: str, code_or_url: str, *, state: str = "") -> dict[str, Any]:
        """Complete an OAuth2 login flow from a pasted callback URL or raw ``code``."""
        if flow_id in self._done:
            return self._done[flow_id]
        if flow_id in self._syncing:
            return await asyncio.shield(self._syncing[flow_id][1])
        await self._gc_logins()
        entry = self._logins.get(flow_id)
        if entry is None:
            return {"flow_id": flow_id, "method": "oauth", "state": "expired", "error": "unknown or expired login"}
        mgr, region = entry
        code, st_val = self._parse_oauth_input(code_or_url, state)
        if not code:
            return {
                "flow_id": flow_id,
                "method": "oauth",
                "state": "error",
                "error": "authorization code missing (paste the redirected URL containing ?code=...)",
            }
        flow_obj = getattr(mgr, "_flows", {}).get(flow_id)
        expected = str(getattr(flow_obj, "oauth_state", "") or "")
        if not st_val:
            st_val = expected
        if expected and not secrets.compare_digest(st_val or "", expected):
            return {
                "flow_id": flow_id,
                "method": "oauth",
                "state": "error",
                "error": "OAuth state mismatch",
            }
        try:
            st = await mgr.submit_oauth_code(flow_id, code, st_val)
        except Exception as exc:
            _LOG.warning("OAuth code submit failed: %s", type(exc).__name__)
            return {"flow_id": flow_id, "method": "oauth", "state": "error", "error": str(exc)[:200]}
        if flow_id in self._done:
            return self._done[flow_id]
        if flow_id in self._syncing:
            return await asyncio.shield(self._syncing[flow_id][1])
        if st.state != "done":
            if st.state == "expired":
                self._unregister_oauth_webhook(flow_id)
                self._logins.pop(flow_id, None)
                await _close_obj(mgr)
            return {"flow_id": flow_id, "method": "oauth", "state": st.state, "error": str(st.error or st.state)[:200]}
        if flow_id not in self._logins:
            return {"flow_id": flow_id, "method": "oauth", "state": "expired", "error": "unknown or expired login"}
        return await self._finalize_login(flow_id, "oauth", mgr, region, mint_client_id=True)

    async def async_renew(self) -> dict[str, Any]:
        """Fetch devices, rooms, tokens and keys again with the saved session."""
        if self._closed or self.api is None or not self._allow_session:
            raise LoginError("not logged in to the Xiaomi cloud")
        start_epoch = self._coord.session_epoch
        start_ver = self._coord.snapshot_version
        start_api = self.api
        region = self.data.get("region", "cn")
        old_uid = str(self.data.get("user_id") or "")
        old_dids = {
            str(r["did"])
            for r in (self.data.get("devices") or ())
            if isinstance(r, Mapping) and r.get("did")
        }
        try:
            snap = await self._run_sync(start_api, region)
        except Exception as exc:
            if (
                not self._closed
                and self._coord.session_epoch == start_epoch
                and self.api is start_api
                and is_auth_error(exc)
            ):
                self.report_auth_error(exc)
            raise LoginError(f"account sync failed: {type(exc).__name__}") from exc
        if (
            self._closed
            or self._coord.session_epoch != start_epoch
            or self.api is None
            or self.api is not start_api
            or not self._allow_session
        ):
            raise LoginError("cloud session changed during sync")
        if self._coord.snapshot_version != start_ver:
            return self.summary()
        merged = snapshot_to_dict(snap)
        new_uid = str(merged.get("user_id") or "")
        same_user = not old_uid or not new_uid or old_uid == new_uid
        removed_dids: list[str] = []
        if same_user:
            self._merge_same_user(merged, self.data)
            new_dids = {
                str(r["did"])
                for r in (merged.get("devices") or ())
                if isinstance(r, Mapping) and r.get("did")
            }
            removed_dids = self._compute_removed_dids(old_dids, new_dids)
        await self._commit_snapshot(
            merged,
            expected_epoch=start_epoch,
            expected_api=start_api,
            expected_version=start_ver,
        )
        if removed_dids:
            self._pending_removed_dids = removed_dids
        return self.summary()

    async def _run_sync(
        self,
        api: Any,
        region: str,
        *,
        want_central_cert: bool = True,
        known_bindkeys: Mapping[str, str] | None = None,
        known_dids: Collection[str] | None = None,
        bindkey_dids: Iterable[str] | None = None,
    ) -> Any:
        kw: dict[str, Any] = {}
        if self._sync is self._init_sync:
            wants_cid = self._sync_accepts_client_id
            wants_cert_kw = self._sync_accepts_want_cert
            wants_bk_known = self._sync_accepts_known_bks
            wants_dids_known = self._sync_accepts_known_dids
            wants_bk_dids = self._sync_accepts_bk_dids
        else:
            wants_cid = _accepts_kw(self._sync, "client_id")
            wants_cert_kw = _accepts_kw(self._sync, "want_central_cert")
            wants_bk_known = _accepts_kw(self._sync, "known_bindkeys")
            wants_dids_known = _accepts_kw(self._sync, "known_dids")
            wants_bk_dids = _accepts_kw(self._sync, "bindkey_dids")
        if self.client_id and wants_cid:
            kw["client_id"] = self.client_id
        if not want_central_cert and wants_cert_kw:
            kw["want_central_cert"] = False
        if known_bindkeys is not None and wants_bk_known:
            kw["known_bindkeys"] = known_bindkeys
        if known_dids is not None and wants_dids_known:
            kw["known_dids"] = known_dids
        if bindkey_dids is not None and wants_bk_dids:
            kw["bindkey_dids"] = bindkey_dids
        return await self._sync(api, region, **kw)

    async def async_close(self) -> None:
        if self._delay_save_armed or self._coalesced_save_task is not None or self._dirty_snapshot:
            try:
                await self.async_flush_snapshot()
            except Exception as exc:
                _LOG.warning("cloud snapshot flush on close failed: %s", type(exc).__name__)
        self._closed = True
        inflight = list(self._coord.inflight_inc.values())
        self._invalidate_session()
        self._cancel_pending_save()
        if self._renewer is not None:
            await self._renewer.stop()
            self._renewer = None
        for fid in list(self._oauth_webhooks):
            self._unregister_oauth_webhook(fid)
        for mgr, _ in list(self._logins.values()):
            await _close_obj(mgr)
        self._logins.clear()
        for t in inflight:
            if not t.done():
                t.cancel()
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)
        self._syncing.clear()
        self.cert_listeners.clear()
        self.on_oauth_webhook_done = None
        await _close_obj(self.api)
