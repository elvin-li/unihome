"""Advertisement sources. Every source feeds a :class:`~unihome.ble.adapter.BleAdapter`.

* :class:`BleakSource`: local radio through ``bleak`` (optional dependency,
  imported lazily; ``start`` raises :class:`SourceUnavailable` without it).
* :func:`parse_xiaomihub_state` / :func:`parse_xiaomihub_datagram`: decode what
  xiaomihub publishes (MQTT state documents and the scanner's UDP JSON).
* ESPHome Bluetooth proxy messages are decoded by :mod:`unihome.ble.ad` and
  fed through ``BleAdapter.ingest_esphome_message``; the API connection itself
  belongs to whoever owns the ESPHome socket.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .ad import Advertisement
from .mibeacon import FE95_UUID128, is_mac, normalize_mac

if TYPE_CHECKING:
    from .adapter import BleAdapter

_LOG = logging.getLogger(__name__)
_EID_KEY = re.compile(r"^eid_([0-9a-fA-F]{4})$")


class SourceUnavailable(RuntimeError):
    """The optional dependency for this source is not installed."""


def has_bleak() -> bool:
    try:
        import bleak  # noqa: F401
    except Exception:
        return False
    return True


class BleakSource:
    """Passive scanner. ``scanner_factory`` lets tests inject a fake instead of ``bleak``."""

    def __init__(self, adapter: BleAdapter, *, scanner_factory: Callable[..., Any] | None = None) -> None:
        self.adapter = adapter
        self._factory = scanner_factory
        self._scanner: Any = None
        self.running = False

    def _on_detect(self, device: Any, adv: Any) -> None:
        try:
            raw = (adv.service_data or {}).get(FE95_UUID128)
            if raw is None:
                for k, v in (adv.service_data or {}).items():
                    if "fe95" in str(k).lower():
                        raw = v
                        break
            if raw is None:
                return
            addr = str(getattr(device, "address", "") or "")
            rssi = getattr(adv, "rssi", None)
            self.adapter.ingest_mibeacon(
                bytes(raw), rssi if isinstance(rssi, int) else -75,
                fallback_mac=addr if is_mac(addr) else "",
            )
        except Exception:  # a scanner callback must never raise into bleak
            _LOG.exception("bleak callback failed")

    async def start(self) -> None:
        if self._factory is None:
            try:
                from bleak import BleakScanner
            except Exception as exc:
                raise SourceUnavailable("bleak is not installed") from exc
            self._factory = BleakScanner
        self._scanner = self._factory(detection_callback=self._on_detect)
        await self._scanner.start()
        self.running = True

    async def stop(self) -> None:
        if self._scanner is not None and self.running:
            await self._scanner.stop()
        self.running = False


def hub_node_id(did: str) -> str:
    """xiaomihub's anonymised node id for a device id (``xh_`` + 10 hex of sha1)."""
    return "xh_" + hashlib.sha1(did.strip().encode()).hexdigest()[:10]


def parse_xiaomihub_state(
    topic: str, payload: bytes | str, topic_prefix: str = "xiaomihub",
) -> tuple[str, int | None, list[tuple[int, bytes]]] | None:
    """Parse ``<prefix>/<node_id>/state``. Returns ``(node_id, rssi, [(eid, data)])`` or None."""
    parts = topic.split("/")
    if len(parts) != 3 or parts[0] != topic_prefix or parts[2] != "state" or not parts[1].startswith("xh_"):
        return None
    try:
        doc = json.loads(payload if isinstance(payload, str) else payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(doc, dict):
        return None
    objs: list[tuple[int, bytes]] = []
    for k, v in doc.items():
        m = _EID_KEY.match(k)
        if m and isinstance(v, str):
            try:
                objs.append((int(m.group(1), 16), bytes.fromhex(v)))
            except ValueError:
                continue
    rssi = doc.get("rssi")
    return parts[1], rssi if isinstance(rssi, int) and not isinstance(rssi, bool) else None, objs


def parse_xiaomihub_datagram(data: bytes | str) -> Advertisement | None:
    """Parse the scanner JSON ``{"m": mac, "p": product_id, "r": rssi, "d": fe95_hex}``."""
    try:
        doc = json.loads(data if isinstance(data, str) else data.decode("utf-8"))
        mac = normalize_mac(str(doc["m"]))
        raw = bytes.fromhex(str(doc["d"]))
        rssi = int(doc.get("r", -75))
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        return None
    return Advertisement(mac=mac, rssi=rssi, service_data={0xFE95: raw})
