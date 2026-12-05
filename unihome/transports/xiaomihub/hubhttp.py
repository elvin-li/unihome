"""Read-only HTTP client for the hub's LuCI shim / identity panel (default :18088).

GET only, no redirects, bounded body. Used for (1) auto-discovery of the hub and
the broker it publishes to (``/api/ha-bridge``), (2) DID learning from the
unauthenticated ``topo_graph`` and, when a ``stok`` is supplied, ``devicelist``.
Never POSTs: the hub's write routes (identity, mesh reset, ha-mesh-cmd) are not
ours to call.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from unihome.net.jsonwire import loads_object

if TYPE_CHECKING:
    import aiohttp

_LOG = logging.getLogger(__name__)
MAX_BODY = 1024 * 1024


class HubHttp:
    __slots__ = ("_s", "base", "_timeout")

    def __init__(self, session: aiohttp.ClientSession, base: str, *, timeout: float = 2.0) -> None:
        import aiohttp

        self._s = session
        self.base = base.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def _get(self, path: str) -> dict[str, Any] | None:
        import aiohttp

        try:
            async with self._s.get(self.base + path, timeout=self._timeout,
                                   allow_redirects=False) as resp:
                if resp.status != 200:
                    _LOG.debug("hubhttp GET %s -> HTTP %s", path, resp.status)
                    return None
                raw = await resp.content.read(MAX_BODY + 1)
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            _LOG.debug("hubhttp GET %s failed: %s", path, type(exc).__name__)
            return None
        except Exception as exc:  # noqa: BLE001 - asyncio.TimeoutError on <3.11 variants
            _LOG.debug("hubhttp GET %s failed: %s", path, type(exc).__name__)
            return None
        if len(raw) > MAX_BODY:
            return None
        return loads_object(raw, lossy=False)

    async def ha_bridge(self) -> dict[str, Any] | None:
        """Hub's MQTT bridge config + status (password never included by the hub)."""
        doc = await self._get("/api/ha-bridge")
        if doc is None or "topic_prefix" not in doc or "status" not in doc:
            return None  # not a xiaomihub
        return doc

    async def topo_dids(self) -> list[dict[str, str]]:
        """Leaf devices (did, name, model-ish) from the unauthenticated topo graph."""
        doc = await self._get("/cgi-bin/luci/api/misystem/topo_graph")
        graph = doc.get("graph") if doc else None
        out: list[dict[str, str]] = []
        if isinstance(graph, dict):
            stack = [graph]
            while stack:
                g = stack.pop()
                did = str(g.get("did") or "").strip()
                if did:
                    out.append({"did": did, "name": str(g.get("name") or ""),
                                "hardware": str(g.get("hardware") or ""), "ip": str(g.get("ip") or "")})
                stack.extend(x for x in g.get("leafs") or () if isinstance(x, dict))
        return out

    async def devicelist(self, stok: str) -> list[dict[str, Any]]:
        doc = await self._get(f"/cgi-bin/luci/;stok={stok}/api/misystem/devicelist")
        if doc and doc.get("code") not in (None, 0):
            _LOG.debug("hubhttp devicelist rejected (code=%s)", doc.get("code"))
            return []
        rows = doc.get("list") if doc else None
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
