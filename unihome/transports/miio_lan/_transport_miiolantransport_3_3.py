# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'transport' == '__init__' else _il.import_module('.transport', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MiioLanTransportSplitMixin3:
    __slots__ = ()

    async def _request(self, dev: _Dev, method: str, params: Any, *, retry: bool = True, count_error: bool = True,
                       get_keys: list[PropKey] | None = None, get_did_json: str | None = None,
                       high_prio: bool = False) -> Any:
        """Send one RPC. With ``retry=False`` (non-idempotent calls such as
        actions) the RPC itself is sent at most once; only the handshake that
        precedes it may be retried, because nothing reached the device then."""
        loop = self._loop or asyncio.get_running_loop()
        budget_schedule = (
            (0.25, 0.5, min(0.8, self.max_timeout))
            if (retry and self.retries > 0 and self.timeout >= 0.8)
            else None
        )
        now0 = time.monotonic()
        dtim_idle = dev.last_seen > 0.0 and (now0 - dev.last_seen) > 2.0
        adaptive = retry and self.retries > 0 and dev.rpc_ok >= 2 and dev.rpc_rtt_ms_ewma is not None
        if budget_schedule is not None:
            if adaptive:
                timeout = min(
                    self.max_timeout,
                    max(0.15, dev.rpc_rtt_ms_ewma * 2.5 / 1000.0),
                )
                if dtim_idle:
                    timeout = max(timeout, min(0.45, self.timeout))
            else:
                timeout = min(0.45, self.timeout) if dtim_idle else budget_schedule[0]
        else:
            timeout = (
                min(self.timeout, max(0.30, dev.rpc_rtt_ms_ewma * 3.5 / 1000.0))
                if adaptive
                else self.timeout
            )
        last = "timeout"
        quiet_probe = False
        ambiguous = False
        any_sent = False
        is_multi_get = method == "get_properties" and (
            (get_keys is not None and len(get_keys) > 1)
            or (isinstance(params, list) and len(params) > 1)
        )
        shared_fut = loop.create_future() if retry else None
        pending_keys: list[tuple[tuple[str, int], int]] = []
        sent_at: dict[int, float] = {}
        use_high = high_prio or _REQUEST_HIGH_PRIO.get()
        try:
            async with (dev.sem.high() if (use_high and hasattr(dev.sem, "high")) else dev.sem):
                for attempt in range(self.retries + 1):
                    sent = False
                    if attempt:
                        if quiet_probe and attempt > 1:
                            break
                        delay = (
                            min(self.retry_delay, 0.03)
                            if (attempt == 1 and retry and dev.rpc_ok >= 2)
                            else capped_doubling(self.retry_delay, float("inf"), attempt - 1)
                        )
                        await asyncio.sleep(delay)
                        if dev.rpc_ok == 0 or dev.rpc_misses >= 2:
                            dev.last_hello = None
                    try:
                        if shared_fut is not None and shared_fut.done():
                            t0 = time.monotonic()
                            msg = shared_fut.result()
                        else:
                            now = time.monotonic()
                            if dev.last_hello is None or (now - dev.last_hello) >= HELLO_MAX_AGE:
                                await self._hello(dev, timeout)
                                now = time.monotonic()
                            mid = dev.next_id
                            dev.next_id = (mid + 1) % 2_000_000_000 or 1
                            if get_keys is not None:
                                did_q = get_did_json if get_did_json is not None else dev.did_json
                                p_json = ",".join(f'{{"did":{did_q},"siid":{k.siid},"piid":{k.piid}}}' for k in get_keys)
                                plain = f'{{"id":{mid},"method":"get_properties","params":[{p_json}]}}'.encode()
                            else:
                                plain = encode_request(mid, method, params)
                            pkt = dev.codec.pack(dev.hdr_did, dev.stamp(now), plain)
                            key = (dev.addr, mid)
                            if shared_fut is not None:
                                self._pending[key] = shared_fut
                                pending_keys.append(key)
                                t0 = time.monotonic()
                                sent_at[mid] = t0
                                self._send(pkt, dev.addr)
                                sent = True
                                any_sent = True
                                async with asyncio.timeout(timeout):
                                    msg = await asyncio.shield(shared_fut)
                            else:
                                fut = loop.create_future()
                                self._pending[key] = fut
                                try:
                                    t0 = time.monotonic()
                                    sent_at[mid] = t0
                                    self._send(pkt, dev.addr)
                                    sent = True
                                    any_sent = True
                                    async with asyncio.timeout(timeout):
                                        msg = await fut
                                except TransportError as exc:
                                    if sent and not retry:
                                        raise AmbiguousTransportError(
                                            f"miio {dev.info.did}: aborted after send ({exc})"
                                        ) from exc
                                    raise
                                finally:
                                    self._pending.pop(key, None)
                        ans_mid = msg.get("id")
                        rpc_elapsed = max(0.0, time.monotonic() - sent_at.get(ans_mid, t0))
                        if count_error:
                            self._record_rpc_rtt(rpc_elapsed, dev)
                            self._last_op_rtt_ms[dev.info.did] = (
                                dev.rtt_ms_ewma
                                if dev.rtt_ms_ewma is not None
                                else rpc_elapsed * 1000.0
                            )
                    except _InvalidJsonReplyError as exc:
                        if is_multi_get:
                            raise
                        dev.rpc_misses += 1
                        last = f"{method}: {type(exc).__name__}"
                        if count_error and not self.subscribe:
                            self._record_error(last, err_type=type(exc).__name__)
                        if sent and not retry:
                            ambiguous = True
                            break
                        if shared_fut is not None:
                            self._detach_pending_keys(pending_keys, shared_fut)
                            shared_fut = loop.create_future()
                        continue
                    except (TimeoutError, OSError) as exc:
                        dev.rpc_misses += 1
                        if sent:
                            last = f"{method}: {type(exc).__name__}"
                        else:
                            kind_name = "HandshakeUnreachable" if isinstance(exc, TimeoutError) else type(exc).__name__
                            last = f"hello: {kind_name}"
                        quiet_probe = self.subscribe and count_error and dev.rpc_ok == 0 and dev.last_hello is not None
                        if count_error and not quiet_probe and not self.subscribe:
                            self._record_error(last, err_type=type(exc).__name__)
                        if budget_schedule is not None:
                            sched_to = budget_schedule[min(attempt + 1, len(budget_schedule) - 1)]
                            timeout = max(sched_to, min(self.max_timeout, timeout * 1.5))
                        else:
                            next_to = min(timeout * 2, self.max_timeout)
                            timeout = max(min(self.timeout, self.max_timeout), next_to) if attempt == 0 else next_to
                        if sent and not retry:
                            ambiguous = True
                            break  # the device may have run it already: never resend
                        if attempt == 0 and retry and self.retries > 0 and dev.last_seen > 0.0 and isinstance(exc, TimeoutError):
                            self._maybe_send_subnet_wake(dev, offline_recovery=False)
                        continue
                    dev.rpc_fails = 0
                    dev.rpc_misses = 0
                    dev.rpc_backoff_until = 0.0
                    if count_error:
                        self._mark(dev, True)
                    err = msg.get("error")
                    if err:
                        if type(err) is dict:
                            raw_code = err.get("code")
                            parsed_code = coerce_int(raw_code)
                            err_code = -1 if parsed_code is None else parsed_code
                            is_child_req = get_did_json is not None or (
                                isinstance(params, list)
                                and bool(params)
                                and isinstance(params[0], dict)
                                and params[0].get("did") not in (None, dev.info.did)
                            ) or (
                                isinstance(params, dict)
                                and params.get("did") not in (None, dev.info.did)
                            )
                            if retry and err_code == -9999 and attempt < self.retries and (dev.legacy is False or is_child_req):
                                dev.next_id = (dev.next_id + 100) % 2_000_000_000 or 1
                                if shared_fut is not None:
                                    self._detach_pending_keys(pending_keys, shared_fut)
                                    shared_fut = loop.create_future()
                                continue
                            raise MiioError(err_code, str(err.get("message", "")))
                        raise MiioError(-1, str(err))
                    dev.rpc_ok += 1
                    dev.rpc_unsupported = False
                    return msg.get("result")
        finally:
            self._detach_pending_keys(pending_keys, shared_fut)
            if shared_fut is not None:
                if shared_fut.done() and not shared_fut.cancelled():
                    with contextlib.suppress(BaseException):
                        _ = shared_fut.exception()
                elif not shared_fut.done():
                    shared_fut.cancel()
        if quiet_probe:
            dev.rpc_fails += 1
            if dev.rpc_fails >= 2:
                dev.rpc_unsupported = True
                dev.rpc_unsupported_until = time.monotonic() + 1800.0
                if not dev.park_logged:
                    dev.park_logged = True
                    _LOG.info(
                        "miio %s (%s): answered hello but ignored encrypted RPC; backing off for 30m",
                        dev.info.did, dev.info.model,
                    )
                else:
                    _LOG.debug(
                        "miio %s (%s): answered hello but ignored encrypted RPC; backing off for 30m",
                        dev.info.did, dev.info.model,
                    )
        elif count_error:
            if self.subscribe:
                self._record_error(last, err_type="TimeoutError" if "Timeout" in last else "OSError")
            dev.rpc_fails += 1
            if dev.rpc_fails >= 3:
                dev.rpc_backoff_until = time.monotonic() + capped_doubling(
                    120.0, 1800.0, dev.rpc_fails - 3
                )
            self._mark(dev, False, last)
        if ambiguous:
            raise AmbiguousTransportError(f"miio {dev.info.did}: no reply ({last})")
        if not any_sent:
            raise TransportError(f"miio {dev.info.did}: handshake unreachable ({last})")
        raise TransportError(f"miio {dev.info.did}: no reply ({last})")
    # ------------------------------------------------------------ MIoT
    def _resolve_target(self, did: str) -> tuple[_Dev, _ChildDev | None]:
        if self._udp is None or did in self._excluded:
            raise NotSupported(f"miio: cannot reach {did}")
        dev = self._devs.get(did)
        if dev is not None:
            return dev, None
        child = self._children.get(did)
        if child is not None:
            parent = self._devs.get(child.parent_did)
            if parent is not None and child.parent_did not in self._excluded:
                return parent, child
        raise NotSupported(f"miio: cannot reach {did}")
    def _park_child_unsupported(self, child: _ChildDev, parent: _Dev, reason: str) -> NotSupported:
        child.rpc_unsupported = True
        child.rpc_unsupported_until = time.monotonic() + 1800.0
        if not child.park_logged:
            child.park_logged = True
            _LOG.info("miio %s (via %s): child MIoT RPC unsupported (%s); parking for 30m",
                      child.info.did, parent.info.did, reason)
        else:
            _LOG.debug("miio %s (via %s): child MIoT RPC unsupported (%s); parking for 30m",
                       child.info.did, parent.info.did, reason)
        return NotSupported(f"miio {child.info.did}: {reason}")
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        if not keys:
            return []
        first_did = keys[0].did
        if len(keys) == 1:
            dev, child = self._resolve_target(first_did)
            if child is None:
                return await self._get_dev_list(dev, keys)
            found = await self._get_child(dev, child, keys)
            return [found[keys[0]]]
        single_did = True
        for k in keys:
            if k.did != first_did:
                single_did = False
                break
        if single_did:
            dev, child = self._resolve_target(first_did)
            if child is None:
                return await self._get_dev_list(dev, keys)
            found = await self._get_child(dev, child, keys)
            return [found[k] for k in keys]
        targets = {d: self._resolve_target(d) for d in {k.did for k in keys}}
        by_dev: dict[str, list[PropKey]] = {}
        for k in keys:
            by_dev.setdefault(k.did, []).append(k)
        parts = await asyncio.gather(*(
            (self._get_child(targets[d][0], targets[d][1], ks)
             if targets[d][1] is not None else self._get_dev_list(targets[d][0], ks))
            for d, ks in by_dev.items()
        ))
        found: dict[PropKey, PropValue] = {}
        for part in parts:
            if isinstance(part, dict):
                found.update(part)
            else:
                for pv in part:
                    found[pv.key] = pv
        return [found[k] for k in keys]
    async def _get_child(self, parent: _Dev, child: _ChildDev, keys: list[PropKey]) -> dict[PropKey, PropValue]:
        uniq = list(dict.fromkeys(keys))
        if parent.legacy:
            raise self._park_child_unsupported(child, parent, "parent is legacy")
        if not child.hints_applied:
            await self._load_child_hints(child)
        step = max(1, child.batch_size)
        chunks = [uniq[i:i + step] for i in range(0, len(uniq), step)]
        out: dict[PropKey, PropValue] = {}
        downsize_retried = False
        tried_step_1 = False
        target_did = child.info.did
        while chunks:
            chunk = chunks.pop(0)
            try:
                result = await self._request(
                    parent, "get_properties", None, get_keys=chunk, get_did_json=child.did_json,
                )
            except MiioError as exc:
                if exc.code in _CHILD_UNSUPPORTED_CODES:
                    raise self._park_child_unsupported(child, parent, str(exc)) from exc
                raise
            except _InvalidJsonReplyError:
                if not downsize_retried and len(chunk) > 1:
                    _LOG.info(
                        "miio %s (via %s): corrupt JSON on %d-prop get; stepping down to chunk=1",
                        target_did, parent.info.did, len(chunk),
                    )
                    downsize_retried = True
                    tried_step_1 = True
                    child.batch_size = 1
                    pending = [k for c in (chunk, *chunks) for k in c]
                    chunks = [[k] for k in pending]
                    continue
                child.rpc_fails += 1
                if child.rpc_fails >= 3:
                    child.rpc_backoff_until = time.monotonic() + capped_doubling(120.0, 1800.0, child.rpc_fails - 3)
                raise
            except TransportError:
                if not downsize_retried and len(chunk) > 1 and parent.last_hello is not None:
                    downsize_retried = True
                    new_step = 4 if len(chunk) > 4 else 1
                    tried_step_1 = new_step == 1
                    pending = [k for c in (chunk, *chunks) for k in c]
                    chunks = [pending[i:i + new_step] for i in range(0, len(pending), new_step)]
                    continue
                child.rpc_fails += 1
                if child.rpc_fails >= 3:
                    child.rpc_backoff_until = time.monotonic() + capped_doubling(120.0, 1800.0, child.rpc_fails - 3)
                raise
            part = self._match(parent, chunk, result, with_value=True, target_did=target_did)
            if child.rpc_ok == 0 and part and all(pv.code in (-4001, -4004, CODE_MISSING) for pv in part.values()):
                raise self._park_child_unsupported(child, parent, "child returned only missing/unmapped codes")
            if any(pv.code == 0 for pv in part.values()):
                child.rpc_ok += 1
                child.rpc_fails = 0
                child.rpc_backoff_until = 0.0
                child.rpc_unsupported = False
                self._propagate_parent_rtt(parent, target_did)
            if tried_step_1:
                child.batch_size = 1
            out.update(part)
        return out
    async def _get_dev_list(self, dev: _Dev, keys: list[PropKey]) -> list[PropValue]:
        if dev.map_task is not None:
            await self._ensure_legacy_map(dev)
        uniq = keys if len(keys) <= 1 else list(dict.fromkeys(keys))
        if dev.legacy:
            found = await (self._get_roborock(dev, uniq) if dev.is_roborock else self._get_legacy(dev, uniq))
            return [found[k] for k in keys]
        vals = await self._get_dev_miot_list(dev, uniq)
        if vals is None:
            found = await (self._get_roborock(dev, uniq) if dev.is_roborock else self._get_legacy(dev, uniq))
            return [found[k] for k in keys]
        if len(uniq) == len(keys):
            return vals
        by_k = dict(zip(uniq, vals, strict=True))
        return [by_k[k] for k in keys]
    @staticmethod
    def _step_down_json_chunks(dev: _Dev, remaining_chunks: list[list[PropKey]]) -> list[list[PropKey]]:
        dev.parallel_ok = False
        dev.batch_size = 1
        return [[k] for c in remaining_chunks for k in c]
    async def _get_dev_miot_list(self, dev: _Dev, uniq: list[PropKey]) -> list[PropValue] | None:
        """Batched ``get_properties``, 10 props per packet; None means device is legacy."""
        step = max(1, dev.batch_size)
        chunks = [uniq] if len(uniq) <= step else [uniq[i:i + step] for i in range(0, len(uniq), step)]
        out: list[PropValue] = []
        downsize_retried = False
        tried_step_1 = False
        parallel = len(chunks) > 1 and self.max_inflight > 1 and dev.parallel_ok
        ci = 0
        while ci < len(chunks):
            if parallel and dev.legacy is not None and len(chunks) - ci > 1 and not downsize_retried:
                try:
                    parts = await asyncio.gather(*(self._get_chunk_list(dev, c) for c in chunks[ci:]))
                except (MiioError, NotSupported):
                    raise
                except _InvalidJsonReplyError:
                    if any(len(c) > 1 for c in chunks[ci:]):
                        _LOG.info(
                            "miio %s (%s): corrupt JSON on multi-prop get; stepping down to chunk=1",
                            dev.info.did, dev.info.model,
                        )
                        downsize_retried = True
                        parallel = False
                        tried_step_1 = True
                        chunks = self._step_down_json_chunks(dev, chunks[ci:])
                        ci = 0
                        continue
                    raise
                except TransportError:
                    _LOG.info("miio %s: parallel get failed, using one packet at a time", dev.info.did)
                    dev.parallel_ok = False
                    parallel = False
                    continue
                for part in parts:
                    if part is None:
                        return None
                    out.extend(part)
                return out
            chunk = chunks[ci]
            try:
                part = await self._get_chunk_list(dev, chunk)
            except (MiioError, NotSupported):
                raise
            except _InvalidJsonReplyError:
                if not downsize_retried and len(chunk) > 1:
                    _LOG.info(
                        "miio %s (%s): corrupt JSON on %d-prop get; stepping down to chunk=1",
                        dev.info.did, dev.info.model, len(chunk),
                    )
                    downsize_retried = True
                    parallel = False
                    tried_step_1 = True
                    chunks = self._step_down_json_chunks(dev, chunks[ci:])
                    ci = 0
                    continue
                raise
            except TransportError:
                if not downsize_retried and len(chunk) > 1 and dev.last_hello is not None:
                    downsize_retried = True
                    parallel = False
                    if len(chunk) > 4:
                        new_step = 4
                        dev.batch_size = min(dev.batch_size, 4)
                    else:
                        new_step = 1
                        tried_step_1 = True
                    pending_keys = [k for c in chunks[ci:] for k in c]
                    chunks = [pending_keys[i:i + new_step] for i in range(0, len(pending_keys), new_step)]
                    ci = 0
                    continue
                raise
            if part is None:
                return None
            if tried_step_1:
                dev.batch_size = 1
            out.extend(part)
            ci += 1
        return out
    @staticmethod
    def _looks_legacy_unsupported_result(result: Any) -> bool:
        if result is None:
            return True
        if isinstance(result, dict):
            code = result.get("code")
            return type(code) is int and code in METHOD_NOT_FOUND
        if isinstance(result, list) and result:
            if all(isinstance(x, dict) and type(x.get("code")) is int and x.get("code") in METHOD_NOT_FOUND for x in result):
                return True
            if result == ["unknown_method"]:
                return True
        return False
    def _park_dev_unsupported(self, dev: _Dev, code: int, msg: str) -> _MiioNotSupported:
        if dev.rpc_ok == 0 and not dev.legacy_rules and not dev.action_rules:
            dev.rpc_unsupported = True
            dev.rpc_unsupported_until = time.monotonic() + 1800.0
            if not dev.park_logged:
                dev.park_logged = True
                _LOG.info(
                    "miio %s (%s): local MIoT RPC unsupported (%s); parking for 30m",
                    dev.info.did, dev.info.model, code,
                )
        return _MiioNotSupported(code, msg)
    async def _get_chunk_list(self, dev: _Dev, chunk: list[PropKey]) -> list[PropValue] | None:
        """One ``get_properties`` packet; None means the device turned out to be legacy."""
        legacy_probe = dev.legacy is None and (bool(dev.legacy_map) or dev.is_roborock)
        try:
            result = await self._request(dev, "get_properties", None, count_error=not legacy_probe, get_keys=chunk)
        except MiioError as exc:
            if exc.code in METHOD_NOT_FOUND:
                if legacy_probe:
                    dev.legacy = True
                    return None
                if not dev.legacy_map and not dev.is_roborock:
                    raise self._park_dev_unsupported(dev, exc.code, str(exc)) from exc
            raise
        except _InvalidJsonReplyError:
            raise
        except TransportError:
            if legacy_probe and dev.last_hello is not None:
                dev.legacy = True
                return None
            raise
        if legacy_probe and self._looks_legacy_unsupported_result(result):
            dev.legacy = True
            return None
        if legacy_probe:
            self._mark(dev, True)
        dev.legacy = False
        return self._match_list(dev, chunk, result, with_value=True)
    @staticmethod
    def _parse_item_code(item: dict[str, Any]) -> int:
        err = item.get("error")
        if err:
            if isinstance(err, dict):
                val = coerce_int(err.get("code"))
                if val is not None and val != 0:
                    return val
            return -1
        raw_code = item.get("code", 0)
        if raw_code is None:
            return 0
        val = coerce_int(raw_code)
        return -1 if val is None else val
    def _match_list(self, dev: _Dev, chunk: list[PropKey], result: Any,
                    *, with_value: bool, target_did: str | None = None) -> list[PropValue]:
        now = time.monotonic()
        kind = self.kind
        if type(result) is list and len(result) == len(chunk) and target_did is None:
            out: list[PropValue] = []
            in_order = True
            for k, item in zip(chunk, result, strict=True):
                if type(item) is not dict:
                    in_order = False
                    break
                raw_s = item.get("siid")
                raw_p = item.get("piid")
                if type(raw_s) is not int or type(raw_p) is not int or raw_s != k.siid or raw_p != k.piid:
                    in_order = False
                    break
                out.append(PropValue(key=k, value=item.get("value") if with_value else None,
                                     code=self._parse_item_code(item), ts=now, source=kind))
            if in_order:
                return out

        idx: dict[tuple[int, int], dict] = {}
        fallback_code: int | None = None
        if isinstance(result, dict):
            if "siid" in result and "piid" in result:
                siid = coerce_int(result["siid"])
                piid = coerce_int(result["piid"])
                if siid is not None and piid is not None:
                    idx[(siid, piid)] = result
            if result.get("error"):
                fallback_code = self._parse_item_code(result)
            elif "code" in result and result["code"] is not None:
                parsed = self._parse_item_code(result)
                if parsed != 0 or (not with_value and not ("siid" in result and "piid" in result)):
                    fallback_code = parsed
            elif not with_value and not ("siid" in result and "piid" in result):
                fallback_code = 0
        elif isinstance(result, list):
            if not with_value and result in (["ok"], [0]):
                fallback_code = 0
            for item in result:
                if not isinstance(item, dict):
                    continue
                if target_did is not None and "did" in item:
                    item_did = str(item["did"])
                    if item_did != target_did and item_did != dev.info.did:
                        continue
                if "siid" in item and "piid" in item:
                    siid = coerce_int(item["siid"])
                    piid = coerce_int(item["piid"])
                    if siid is not None and piid is not None:
                        idx[(siid, piid)] = item
                elif fallback_code is None:
                    if item.get("error"):
                        fallback_code = self._parse_item_code(item)
                    elif "code" in item and item["code"] is not None:
                        parsed = self._parse_item_code(item)
                        if parsed != 0 or not with_value:
                            fallback_code = parsed
                    elif not with_value:
                        fallback_code = 0
        elif not with_value and (result == "ok" or (type(result) is int and result == 0) or result is True):
            fallback_code = 0
        out = []
        for k in chunk:
            item = idx.get((k.siid, k.piid))
            if item is None:
                code = fallback_code if fallback_code is not None else CODE_MISSING
                out.append(PropValue(key=k, value=None, code=code, ts=now, source=kind))
            else:
                out.append(PropValue(key=k, value=item.get("value") if with_value else None,
                                     code=self._parse_item_code(item), ts=now, source=kind))
        return out
    def _match(self, dev: _Dev, chunk: list[PropKey], result: Any,
               *, with_value: bool, target_did: str | None = None) -> dict[PropKey, PropValue]:
        return dict(zip(chunk, self._match_list(dev, chunk, result, with_value=with_value, target_did=target_did),
                        strict=True))
    async def _get_legacy(self, dev: _Dev, keys: list[PropKey]) -> dict[PropKey, PropValue]:
        out: dict[PropKey, PropValue] = {}
        lmap = dev.legacy_map
        lrules = dev.legacy_rules
        mapped = [k for k in keys if (k.siid, k.piid) in lmap] if lmap else []
        for k in keys:
            if k not in mapped:
                out[k] = PropValue(key=k, value=None, code=CODE_UNMAPPED, source=self.kind)
        for i in range(0, len(mapped), BATCH):
            chunk = mapped[i:i + BATCH]
            names = [lmap[(k.siid, k.piid)] for k in chunk]  # type: ignore[index]
            result = await self._request(dev, "get_prop", names)
            values = result if isinstance(result, list) else []
            for j, k in enumerate(chunk):
                if j < len(values):
                    rule = lrules.get((k.siid, k.piid)) if lrules else None
                    v = rule.decode(values[j]) if rule is not None else values[j]
                    out[k] = PropValue(key=k, value=v, source=self.kind)
                else:
                    out[k] = PropValue(key=k, value=None, code=CODE_MISSING, source=self.kind)
        return out
    async def _get_roborock(self, dev: _Dev, keys: list[PropKey]) -> dict[PropKey, PropValue]:
        result = await self._request(dev, "get_status", [])
        status = result[0] if isinstance(result, list) and result else result
        if not isinstance(status, dict):
            return {k: PropValue(key=k, value=None, code=CODE_MISSING, source=self.kind) for k in keys}
        return decode_roborock_status(status, keys, source=self.kind)
    async def _set_roborock(self, dev: _Dev, vals: list[PropValue]) -> list[PropValue]:
        return await self._write_plans(dev, ((v, encode_roborock_set(v)) for v in vals))
