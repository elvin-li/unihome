"""Shared hub push-key and confirmed-online TTL state mixin for central/local hub transports."""
from __future__ import annotations

import time
from collections.abc import Collection

CONFIRMED_ONLINE_TTL_S = 1800.0
_MAX_PUSHED_KEYS_PER_DID = 128
_MAX_CONFIRMED_ONLINE_DIDS = 8192


class HubPushStateMixin:
    """Shared bounded push-key tracking and confirmed-online TTL state for hub transports.

    Used by both hardware central hub (``CentralMipsTransport``) and local virtual hub
    (``LinkedXiaomiHubTransport``) so push freshness, bounded eviction, and online-TTL
    semantics stay consistent while each transport keeps its own wire protocol.
    """

    _pushed_keys: dict[str, dict[tuple[int, int], float]]
    _confirmed_online_dids: dict[str, float]
    _confirmed_online_ttl_s: float = CONFIRMED_ONLINE_TTL_S

    def _init_hub_push_state(self) -> None:
        self._pushed_keys = {}
        self._confirmed_online_dids = {}

    def _record_pushed_key(self, did: str, siid: int, piid: int, now: float | None = None) -> float:
        ts = time.monotonic() if now is None else now
        kmap = self._pushed_keys.setdefault(did, {})
        if len(kmap) >= _MAX_PUSHED_KEYS_PER_DID and (siid, piid) not in kmap:
            kmap.pop(next(iter(kmap)), None)
        kmap[(siid, piid)] = ts
        return ts

    def _has_recent_pushed_key(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        max_age_s: float | None = None,
        now: float | None = None,
    ) -> bool:
        kmap = self._pushed_keys.get(did)
        if not kmap:
            return False
        ts = kmap.get((siid, piid))
        if ts is None:
            return False
        if max_age_s is not None:
            cur = time.monotonic() if now is None else now
            if (cur - ts) > float(max_age_s):
                return False
        return True

    def _is_confirmed_online_cached(self, did: str, *, now: float | None = None) -> bool:
        ts = self._confirmed_online_dids.get(did)
        if ts is None:
            return False
        cur = time.monotonic() if now is None else now
        return (cur - ts) < self._confirmed_online_ttl_s

    def _touch_confirmed_online(self, did: str, *, now: float | None = None) -> bool:
        """Record live activity for *did* and return whether it was already confirmed within TTL."""
        cur = time.monotonic() if now is None else now
        prev = self._confirmed_online_dids.get(did)
        was_confirmed = prev is not None and (cur - prev) < self._confirmed_online_ttl_s
        if len(self._confirmed_online_dids) >= _MAX_CONFIRMED_ONLINE_DIDS and did not in self._confirmed_online_dids:
            self._confirmed_online_dids.clear()
        self._confirmed_online_dids[did] = cur
        return was_confirmed

    def _discard_hub_device_state(self, did: str) -> None:
        self._pushed_keys.pop(did, None)
        self._confirmed_online_dids.pop(did, None)

    def _prune_hub_device_state(self, valid_dids: Collection[str]) -> None:
        if self._pushed_keys:
            for dk in [dk for dk in self._pushed_keys if dk not in valid_dids]:
                del self._pushed_keys[dk]
        if self._confirmed_online_dids:
            for dk in [dk for dk in self._confirmed_online_dids if dk not in valid_dids]:
                del self._confirmed_online_dids[dk]

    def _clear_hub_push_state(self) -> None:
        self._pushed_keys.clear()
        self._confirmed_online_dids.clear()


__all__ = ["CONFIRMED_ONLINE_TTL_S", "HubPushStateMixin"]
