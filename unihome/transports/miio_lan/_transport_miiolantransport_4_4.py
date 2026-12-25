# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'transport' == '__init__' else _il.import_module('.transport', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MiioLanTransportSplitMixin4:
    __slots__ = ()

    async def _write_plans(self, dev: _Dev, planned: Iterable[tuple[PropValue, Any]]) -> list[PropValue]:
        """Send each ``(value, (method, params) or None)`` as its own miio call, in order (the
        iterable may compute plans lazily); ``None`` -> unmapped, ``"ok"`` / ``["ok"]`` / ``0`` -> 0."""
        res: list[PropValue] = []
        for v, plan in planned:
            if plan is None:
                res.append(PropValue(key=v.key, value=v.value, code=CODE_UNMAPPED, source=self.kind))
                continue
            method, params = plan
            tok = _REQUEST_HIGH_PRIO.set(True)
            try:
                result = await self._request(dev, method, params)
            except TransportError as exc:
                res.append(PropValue(key=v.key, value=v.value, code=getattr(exc, "code", None) or -1,
                                     source=self.kind))
                continue
            finally:
                _REQUEST_HIGH_PRIO.reset(tok)
            ok = (
                result == "ok"
                or (isinstance(result, list) and result[:1] in (["ok"], [0]))
                or (type(result) is int and result == 0)
                or result is True
                or (
                    isinstance(result, dict)
                    and not result.get("error")
                    and (
                        result.get("code") is None
                        or (type(result.get("code")) is int and is_write_ok(result["code"]))
                    )
                )
            )
            res.append(PropValue(key=v.key, value=v.value, code=0 if ok else -1, source=self.kind))
        return res
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        nhub = getattr(self, "_native_hub", None)
        nbid = getattr(self, "_native_bus_id", None)
        if nhub is not None and nbid is not None:
            for v in values:
                nhub.miio_invalidate_prop(nbid, v.key.did, v.key.siid, v.key.piid)
        targets = {d: self._resolve_target(d) for d in {v.key.did for v in values}}
        by_dev: dict[str, list[PropValue]] = {}
        for v in values:
            by_dev.setdefault(v.key.did, []).append(v)

        async def one(target: tuple[_Dev, _ChildDev | None], vals: list[PropValue]) -> list[PropValue]:
            dev, child = target
            if child is not None:
                if dev.legacy:
                    raise self._park_child_unsupported(child, dev, "parent is legacy")
                res: list[PropValue] = []
                step = min(max(1, child.batch_size), _SET_BATCH)
                for i in range(0, len(vals), step):
                    chunk = vals[i:i + step]
                    params = [{"did": child.info.did, "siid": v.key.siid, "piid": v.key.piid,
                               "value": v.value} for v in chunk]
                    try:
                        result = await self._request(dev, "set_properties", params, high_prio=True)
                    except MiioError as exc:
                        if exc.code in _CHILD_UNSUPPORTED_CODES:
                            raise self._park_child_unsupported(child, dev, str(exc)) from exc
                        raise
                    self._propagate_parent_rtt(dev, child.info.did)
                    got = self._match(dev, [v.key for v in chunk], result, with_value=False, target_did=child.info.did)
                    for v in chunk:
                        pv = got[v.key]
                        res.append(PropValue(key=v.key, value=v.value,
                                             code=0 if is_write_ok(pv.code) else pv.code,
                                             source=self.kind,
                                             origin=CLIENT_FILLED_ORIGIN))
                return res
            if dev.map_task is not None:
                await self._ensure_legacy_map(dev)
            if dev.legacy:
                if dev.is_roborock:
                    return await self._set_roborock(dev, vals)
                return await self._set_legacy(dev, vals)
            res: list[PropValue] = []
            step = min(max(1, dev.batch_size), _SET_BATCH)
            for i in range(0, len(vals), step):
                chunk = vals[i:i + step]
                if not dev.hdr_did and (not dev.info.did or dev.info.did.startswith(("miio-", "lan-"))):
                    await self._hello(dev, self.timeout)
                rpc_did = str(dev.hdr_did) if (dev.hdr_did and (not dev.info.did or dev.info.did.startswith(("miio-", "lan-")))) else dev.info.did
                params = [{"did": rpc_did, "siid": v.key.siid, "piid": v.key.piid,
                           "value": v.value} for v in chunk]
                try:
                    result = await self._request(dev, "set_properties", params, high_prio=True)
                except MiioError as exc:
                    if exc.code in METHOD_NOT_FOUND:
                        if dev.legacy is None and (dev.legacy_rules or dev.is_roborock):
                            dev.legacy = True          # first contact was a write: learn it here
                            return await (self._set_roborock(dev, vals) if dev.is_roborock else self._set_legacy(dev, vals))
                        if not dev.legacy_map and not dev.is_roborock:
                            raise self._park_dev_unsupported(dev, exc.code, str(exc)) from exc
                    raise
                if i == 0 and dev.legacy is None and (dev.legacy_rules or dev.is_roborock) and self._looks_legacy_unsupported_result(result):
                    dev.legacy = True
                    return await (self._set_roborock(dev, vals) if dev.is_roborock else self._set_legacy(dev, vals))
                got = self._match(dev, [v.key for v in chunk], result, with_value=False)
                for v in chunk:
                    pv = got[v.key]
                    res.append(PropValue(key=v.key, value=v.value,
                                         code=0 if is_write_ok(pv.code) else pv.code,
                                         source=self.kind,
                                         origin=CLIENT_FILLED_ORIGIN))
            return res

        parts = await asyncio.gather(*(one(targets[d], vs) for d, vs in by_dev.items()))
        queue = {d: iter(p) for d, p in zip(by_dev, parts, strict=True)}
        return [next(queue[v.key.did]) for v in values]
    async def _set_legacy(self, dev: _Dev, vals: list[PropValue]) -> list[PropValue]:
        """Legacy write through the model's miio setter."""
        lrules = dev.legacy_rules
        plans = []
        for v in vals:
            rule = lrules.get((v.key.siid, v.key.piid)) if lrules else None
            plans.append(rule.encode(v.value) if rule is not None else None)
        if not any(plans):
            raise NotSupported(f"miio {dev.info.did}: legacy device, no setter for these properties")
        return await self._write_plans(dev, zip(vals, plans, strict=True))
    async def _exec_mapped_action(
        self, dev: _Dev, call: ActionCall, plan: tuple[str, Any] | None, label: str
    ) -> dict:
        if plan is None:
            raise NotSupported(f"miio {call.did}: unsupported {label} action {call.siid}.{call.aiid}")
        method, params = plan
        try:
            result = await self._request(dev, method, params, retry=False, high_prio=True)
        except MiioError as exc:
            _raise_mapped_action_error(call.did, exc)
        return _normalize_action_result(call.did, result)
    async def _call_roborock_action(self, dev: _Dev, call: ActionCall) -> dict:
        plan = encode_roborock_action(call)
        if plan is None:
            arules = dev.action_rules
            rule = arules.get((call.siid, call.aiid)) if arules else None
            plan = rule.encode(call.params) if rule is not None else None
        return await self._exec_mapped_action(dev, call, plan, "roborock")
    async def _call_legacy_action(self, dev: _Dev, call: ActionCall) -> dict:
        arules = dev.action_rules
        rule = arules.get((call.siid, call.aiid)) if arules else None
        plan = rule.encode(call.params) if rule is not None else None
        return await self._exec_mapped_action(dev, call, plan, "legacy")
    async def _try_fallback_action(self, dev: _Dev, call: ActionCall) -> dict | None:
        if dev.is_roborock:
            dev.legacy = True
            return await self._call_roborock_action(dev, call)
        if dev.action_rules or dev.legacy_rules:
            dev.legacy = True
            return await self._call_legacy_action(dev, call)
        return None
    async def call_action(self, call: ActionCall) -> dict:
        dev, child = self._resolve_target(call.did)
        if child is None and dev.map_task is not None:
            await self._ensure_legacy_map(dev)
        if child is None and dev.legacy:
            if dev.is_roborock:
                return await self._call_roborock_action(dev, call)
            return await self._call_legacy_action(dev, call)
        if child is None and not dev.hdr_did and (not call.did or call.did.startswith(("miio-", "lan-"))):
            await self._hello(dev, self.timeout)
        act_did = str(dev.hdr_did) if (child is None and dev.hdr_did and (not call.did or call.did.startswith(("miio-", "lan-")))) else call.did
        params = {"did": act_did, "siid": call.siid, "aiid": call.aiid, "in": list(call.params)}
        try:
            result = await self._request(dev, "action", params, retry=False, high_prio=True)
        except MiioError as exc:
            if child is None and exc.code in METHOD_NOT_FOUND and dev.legacy is None:
                fallback = await self._try_fallback_action(dev, call)
                if fallback is not None:
                    return fallback
            if child is None and exc.code in METHOD_NOT_FOUND and not dev.legacy_map and not dev.is_roborock:
                self._park_dev_unsupported(dev, exc.code, str(exc))
                raise NotSupported(f"miio {call.did}: action unsupported ({exc.code})") from exc
            if child is not None and exc.code in _CHILD_UNSUPPORTED_CODES:
                raise self._park_child_unsupported(child, dev, str(exc)) from exc
            _raise_mapped_action_error(call.did, exc)
        if child is None and dev.legacy is None and self._looks_legacy_unsupported_result(result):
            fallback = await self._try_fallback_action(dev, call)
            if fallback is not None:
                return fallback
        if child is not None and dev.info.did in self._last_op_rtt_ms:
            self._propagate_parent_rtt(dev, child.info.did)
        return _normalize_action_result(call.did, result)
