"""BLE adapter: advertisements in, ``PropValue`` / ``Event`` out on the bus.

Zero configuration: ``BleAdapter(bus)`` works as is. Bindkeys, device ids,
models and names come from an injected :class:`KeyProvider`, which the daemon
fills from the cloud account sync. Devices the provider does not know are
ignored (unless ``BleSettings.accept_unknown_plain`` is switched on, which
only ever applies to unencrypted beacons). There is no BLE-only UI or config
file; ``BleSettings`` is a plain defaulted dataclass the daemon may fill from
its single settings file.

Sources (all feed the same pipeline):

* :meth:`ingest_mibeacon` raw FE95 service data (bleak, or anything else)
* :meth:`ingest_advertisement` / :meth:`ingest_raw_adv` parsed or raw AD bytes
* :meth:`ingest_esphome_message` ESPHome Bluetooth proxy message payloads
* :meth:`ingest_xiaomihub_state` xiaomihub MQTT state documents
* :meth:`ingest_xiaomihub_datagram` xiaomihub scanner UDP JSON

Published values carry ``source=TransportKind.BLE`` unless the caller names the path that
relayed the frame (xiaomihub). The router counts them as push (``push_sources``), so a
device that BLE keeps current is not polled over another path.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field, fields
from typing import Any, Protocol

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, Event, PropKey, PropValue, TransportKind

from . import mesh as meshmod
from .ad import Advertisement, parse_ad_structures, parse_esphome_message
from .bthome import (
    BTHOME_V1_ENC_UUID16,
    BTHOME_V1_UUID16,
    BTHOME_V2_UUID16,
    BTHomeError,
    bthome_to_updates,
    parse_bthome,
)
from .catalog import decode_for_model
from .mibeacon import (
    MiBeaconError, MiBeaconObject, decrypt_payload, normalize_mac, parse_frame, parse_objects,
)
from .objects import PROPS, decode_object, event_args
from .sources import hub_node_id, parse_xiaomihub_datagram, parse_xiaomihub_state

_LOG = logging.getLogger(__name__)
_MAX_DEVS = 4096
_REBOOT_SILENCE_S = 600.0


@dataclass(frozen=True, slots=True)
class BleKeyInfo:
    """What the cloud account knows about one BLE device."""

    mac: str
    bindkey: bytes | None = field(default=None, repr=False)  # 16 bytes (or a 12 byte legacy token)
    did: str = ""                  # MIoT did; default ``ble_<mac>``
    model: str = ""
    name: str = ""
    hub_did: str = ""              # did xiaomihub uses for this device, if different

    @staticmethod
    def from_hex(mac: str, bindkey_hex: str = "", **kw: Any) -> BleKeyInfo:
        key = bytes.fromhex(bindkey_hex) if bindkey_hex else None
        return BleKeyInfo(mac=normalize_mac(mac), bindkey=key, **kw)


class KeyProvider(Protocol):
    """Injected by the daemon. Must be cheap and non-blocking (serve from a cache)."""

    def lookup(self, mac: str) -> BleKeyInfo | None: ...


class CachedKeyProvider:
    """In-memory provider. The cloud sync calls :meth:`replace` after each refresh."""

    def __init__(self, entries: Iterable[BleKeyInfo] = ()) -> None:
        self._by_mac: dict[str, BleKeyInfo] = {}
        self.replace(entries)

    def replace(self, entries: Iterable[BleKeyInfo]) -> None:
        self._by_mac = {normalize_mac(e.mac): e for e in entries}

    def lookup(self, mac: str) -> BleKeyInfo | None:
        return self._by_mac.get(mac)

    def __len__(self) -> int:
        return len(self._by_mac)


@dataclass(slots=True)
class BleSettings:
    """Every field has a default; unknown keys are ignored by :meth:`from_dict`."""

    enabled: bool = True
    publish_rssi: bool = False
    accept_unknown_plain: bool = False   # publish unencrypted beacons of devices not in the account
    accept_bthome_plain: bool = True     # accept unencrypted BTHome v1/v2 sensors without cloud keys
    dedup_window: int = 16               # recent frame counters remembered per device
    xiaomihub_topic_prefix: str = "xiaomihub"
    catalog: bool = True                 # decode with the per-model catalog (unihome.ble.catalog)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> BleSettings:
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in names})


@dataclass(slots=True)
class MeshNode:
    did: str
    address: int
    formats: dict[tuple[int, int], str] = field(default_factory=dict)  # (siid, piid) -> MIoT format


@dataclass(slots=True)
class _Dev:
    mac: str
    did: str
    model: str
    name: str
    key: bytes | None = field(repr=False)
    hub_did: str
    recent: deque[int]
    max_cnt: int | None = None
    last_seen: float = 0.0
    reboot_cnt: int | None = None
    reboot_hits: int = 0


class BleAdapter:
    def __init__(
        self, bus: EventBus, key_provider: KeyProvider | None = None,
        settings: BleSettings | None = None,
    ) -> None:
        self.bus = bus
        self.keys: KeyProvider = key_provider if key_provider is not None else CachedKeyProvider()
        self.settings = settings or BleSettings()
        self._devs: dict[str, _Dev] = {}
        self._by_did: set[str] = set()
        self._by_hub_node: dict[str, str] = {}
        self._mesh: meshmod.MeshDecoder | None = None
        self._mesh_nodes: dict[int, MeshNode] = {}
        self.stats: dict[str, int] = {
            "frames": 0, "published": 0, "duplicate": 0, "unknown_device": 0,
            "no_key": 0, "decrypt_failed": 0, "bad_frame": 0, "mesh_messages": 0,
            "plain_rejected": 0,
        }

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
            return dev
        info = self.keys.lookup(mac)
        if info is None:
            allow = self.settings.accept_unknown_plain if allow_plain_unknown is None else allow_plain_unknown
            if not (plain and allow):
                self.stats["unknown_device"] += 1
                return None
            info = BleKeyInfo(mac=mac, model=default_model, name=default_name)
        return self._add(info)

    def _add(self, info: BleKeyInfo) -> _Dev:
        mac = normalize_mac(info.mac)
        self._devs.pop(mac, None)
        while len(self._devs) >= _MAX_DEVS:
            old_mac, old_dev = next(iter(self._devs.items()))
            del self._devs[old_mac]
            if not any(d.did == old_dev.did for d in self._devs.values()):
                self._by_did.discard(old_dev.did)
            old_hub = hub_node_id(old_dev.hub_did or old_dev.did)
            if self._by_hub_node.get(old_hub) == old_mac:
                self._by_hub_node.pop(old_hub, None)
        dev = _Dev(
            mac=mac, did=info.did or f"ble_{mac.replace(':', '').lower()}", model=info.model,
            name=info.name, key=info.bindkey, hub_did=info.hub_did,
            recent=deque(maxlen=max(2, self.settings.dedup_window)),
        )
        self._devs[mac] = dev
        self._by_did.add(dev.did)
        self._by_hub_node[hub_node_id(dev.hub_did or dev.did)] = mac
        return dev

    def forget_cache(self) -> None:
        """Drop resolved devices; call after the key provider refreshed."""
        self._devs.clear()
        self._by_did.clear()
        self._by_hub_node.clear()

    async def list_devices(self) -> list[DeviceInfo]:
        return [
            DeviceInfo(did=d.did, model=d.model, name=d.name or d.did, mac=d.mac, protocol="ble")
            for d in self._devs.values()
        ]

    def can_reach(self, did: str) -> bool:
        return did in self._by_did

    # ---- ingestion ---------------------------------------------------------

    def ingest_mibeacon(self, raw: bytes, rssi: int = -75, *, fallback_mac: str = "",
                        source: TransportKind | None = None) -> int:
        """Handle FE95 service data. Returns the number of bus messages published."""
        if not self.settings.enabled:
            return 0
        self.stats["frames"] += 1
        try:
            frame = parse_frame(raw, fallback_mac)
        except MiBeaconError:
            self.stats["bad_frame"] += 1
            return 0
        if frame.is_mesh and frame.mesh_unprovisioned:
            return 0
        if not frame.has_object:
            return 0
        dev = self._resolve(frame.mac, plain=not frame.encrypted)
        if dev is None:
            return 0
        if frame.encrypted and not dev.key:
            self.stats["no_key"] += 1
            return 0
        try:
            plain, cnt = decrypt_payload(frame, dev.key or b"")
        except MiBeaconError:
            self.stats["decrypt_failed"] += 1
            return 0
        if frame.encrypted and frame.version >= 4:
            now = time.monotonic()
            if dev.max_cnt is not None and cnt <= dev.max_cnt:
                reset_ok = False
                if dev.last_seen > 0.0 and (now - dev.last_seen) >= _REBOOT_SILENCE_S and (
                    cnt < dev.max_cnt or cnt in (0, 1)
                ):
                    reset_ok = True
                elif cnt < dev.max_cnt:
                    if dev.reboot_cnt is not None and cnt > dev.reboot_cnt:
                        dev.reboot_hits += 1
                        dev.reboot_cnt = cnt
                        if dev.reboot_hits >= 2:
                            reset_ok = True
                    else:
                        dev.reboot_cnt = cnt
                        dev.reboot_hits = 1
                elif dev.reboot_cnt is not None and cnt > dev.reboot_cnt:
                    dev.reboot_hits += 1
                    dev.reboot_cnt = cnt
                    if dev.reboot_hits >= 2:
                        reset_ok = True
                if not reset_ok:
                    self.stats["duplicate"] += 1
                    return 0
                dev.recent.clear()
            dev.reboot_cnt = None
            dev.reboot_hits = 0
            dev.max_cnt = cnt
            dev.last_seen = now
            dev.recent.append(cnt)
            return self._publish_objects(dev, parse_objects(plain), rssi, source, pdid=frame.product_id)
        if cnt in dev.recent:
            self.stats["duplicate"] += 1
            return 0
        n = self._publish_objects(dev, parse_objects(plain), rssi, source, pdid=frame.product_id)
        if n > 0:
            dev.recent.append(cnt)
        return n

    def _decode(self, dev: _Dev, eid: int, data: bytes, pdid: int | None) -> list[Any]:
        """Per-model catalog first (by model, then product id), the generic decoder otherwise."""
        if self.settings.catalog:
            for model in (dev.model, pdid):
                if model:
                    got = decode_for_model(model, eid, data)
                    if got is not None:
                        return got
        return decode_object(eid, data)

    def _publish_objects(self, dev: _Dev, objs: Iterable[Any], rssi: int | None,
                         source: TransportKind | None, *, pdid: int | None = None) -> int:
        source = source if source is not None else TransportKind.BLE
        n = 0
        for o in objs:
            for r in self._decode(dev, o.eid, o.data, pdid):
                if r.kind == "prop":
                    siid, piid = r.spec_id
                    self.bus.publish(busmod.PROP, PropValue(PropKey(dev.did, siid, piid), r.value,
                                                            source=source))
                else:
                    siid, eiid = r.spec_id
                    self.bus.publish(busmod.EVENT, Event(dev.did, siid, eiid,
                                                         event_args(r.value, r.key), source=source))
                n += 1
        if n and self.settings.publish_rssi and rssi is not None:
            siid, piid = PROPS["rssi"]
            self.bus.publish(busmod.PROP, PropValue(PropKey(dev.did, siid, piid), rssi, source=source))
            n += 1
        self.stats["published"] += n
        return n

    def _expects_encryption(self, frame_mac: str, adv_info: BleKeyInfo | None) -> bool:
        if adv_info is not None and adv_info.bindkey:
            return True
        dev = self._devs.get(frame_mac)
        if dev is not None:
            return bool(dev.key)
        info = self.keys.lookup(frame_mac)
        return bool(info is not None and info.bindkey)

    def ingest_bthome(
        self,
        uuid16: int,
        raw: bytes,
        rssi: int = -75,
        *,
        mac: str = "",
        name: str = "",
        source: TransportKind | None = None,
    ) -> int:
        """Handle BTHome v1 (0x181C/0x181E) or v2 (0xFCD2) service data."""
        if not self.settings.enabled:
            return 0
        self.stats["frames"] += 1
        norm_mac = normalize_mac(mac) if mac else ""
        info = self.keys.lookup(norm_mac) if norm_mac else None
        try:
            frame = parse_bthome(uuid16, raw, mac=norm_mac, bindkey=info.bindkey if info else None)
        except BTHomeError as exc:
            msg = str(exc)
            if "bindkey" in msg:
                self.stats["no_key"] += 1
            elif "decrypt" in msg:
                self.stats["decrypt_failed"] += 1
            else:
                self.stats["bad_frame"] += 1
            return 0
        if not frame.mac:
            self.stats["bad_frame"] += 1
            return 0
        if not frame.encrypted and self._expects_encryption(frame.mac, info):
            # A device with a bindkey only sends encrypted BTHome; a plaintext frame for it (from
            # the advertiser's MAC or the MAC inside the payload) is a spoof (R9 S3).
            self.stats["plain_rejected"] += 1
            return 0
        dev = self._resolve(
            frame.mac,
            plain=not frame.encrypted,
            allow_plain_unknown=self.settings.accept_bthome_plain or self.settings.accept_unknown_plain,
            default_name=name,
            default_model="bthome.v2" if frame.version == 2 else "bthome.v1",
        )
        if dev is None:
            return 0
        cnt = frame.counter if frame.counter is not None else frame.packet_id
        if cnt is not None:
            dedup_key: Any = ("bt", cnt)
            if dedup_key in dev.recent:
                self.stats["duplicate"] += 1
                return 0
            dev.recent.append(dedup_key)

        src = source if source is not None else TransportKind.BLE
        props, events = bthome_to_updates(dev.did, frame, src)
        for pv in props:
            self.bus.publish(busmod.PROP, pv)
        for ev in events:
            self.bus.publish(busmod.EVENT, ev)
        n = len(props) + len(events)
        if n and self.settings.publish_rssi and rssi is not None:
            siid, piid = PROPS["rssi"]
            self.bus.publish(busmod.PROP, PropValue(PropKey(dev.did, siid, piid), rssi, source=src))
            n += 1
        self.stats["published"] += n
        return n

    def ingest_advertisement(self, adv: Advertisement, source: TransportKind | None = None) -> int:
        n = 0
        raw = adv.mibeacon
        if raw is not None:
            n += self.ingest_mibeacon(raw, adv.rssi, fallback_mac=adv.mac, source=source)
        for uuid16, bth_raw in (
            (BTHOME_V2_UUID16, adv.bthome_v2),
            (BTHOME_V1_UUID16, adv.bthome_v1),
            (BTHOME_V1_ENC_UUID16, adv.bthome_v1_enc),
        ):
            if bth_raw is not None:
                n += self.ingest_bthome(uuid16, bth_raw, adv.rssi, mac=adv.mac, name=adv.name, source=source)
        if self._mesh is not None:
            for b in adv.mesh_beacons:
                self._mesh.ingest_beacon(b)
            for p in adv.mesh_messages:
                n += self.ingest_mesh_pdu(p, source=source)
        return n

    def ingest_raw_adv(self, mac: str, rssi: int, raw: bytes,
                       source: TransportKind | None = None) -> int:
        return self.ingest_advertisement(parse_ad_structures(mac, rssi, raw), source)

    def ingest_esphome_message(self, msg_type: int, payload: bytes) -> int:
        """Feed an ESPHome Bluetooth proxy advertisement message (ids 67 and 93)."""
        return sum(self.ingest_advertisement(a) for a in parse_esphome_message(msg_type, payload))

    def ingest_xiaomihub_state(self, topic: str, payload: bytes | str) -> int:
        """Feed a ``<prefix>/<node>/state`` MQTT message from xiaomihub."""
        if not self.settings.enabled:
            return 0
        parsed = parse_xiaomihub_state(topic, payload, self.settings.xiaomihub_topic_prefix)
        if parsed is None:
            return 0
        node, rssi, objs = parsed
        mac = self._by_hub_node.get(node)
        dev = self._devs.get(mac) if mac else None
        if dev is None:
            self.stats["unknown_device"] += 1
            return 0
        return self._publish_objects(dev, [MiBeaconObject(e, d) for e, d in objs], rssi,
                                     TransportKind.XIAOMIHUB)

    def ingest_xiaomihub_datagram(self, data: bytes | str) -> int:
        adv = parse_xiaomihub_datagram(data)
        return self.ingest_advertisement(adv, TransportKind.XIAOMIHUB) if adv else 0

    # ---- mesh --------------------------------------------------------------

    def set_mesh(self, decoder: meshmod.MeshDecoder, nodes: Iterable[MeshNode]) -> None:
        """Attach a Mesh network (keys come from the cloud sync, supplied by the daemon)."""
        self._mesh = decoder
        self._mesh_nodes = {n.address: n for n in nodes}

    def ingest_mesh_pdu(self, pdu: bytes, source: TransportKind | None = None) -> int:
        if self._mesh is None or not self.settings.enabled:
            return 0
        n = 0
        for m in self._mesh.ingest_network_pdu(pdu):
            self.stats["mesh_messages"] += 1
            node = self._mesh_nodes.get(m.src)
            if node is None:
                self.stats["unknown_device"] += 1
                continue
            n += self._publish_mesh(node, m, source)
        return n

    def _publish_mesh(self, node: MeshNode, m: meshmod.MeshMessage, source: TransportKind | None) -> int:
        source = source if source is not None else TransportKind.BLE

        def prop(siid: int, piid: int, value: Any) -> int:
            self.bus.publish(busmod.PROP, PropValue(PropKey(node.did, siid, piid), value, source=source))
            return 1

        d = m.data
        if m.kind == "miot_status":
            fmt = node.formats.get((d["siid"], d["piid"]), "")
            v = meshmod.decode_miot_value(fmt, d["raw"])
            return prop(d["siid"], d["piid"], v) if v is not None else 0
        if m.kind == "miot_event":
            self.bus.publish(busmod.EVENT, Event(node.did, d["siid"], d["eiid"],
                                                 [{"raw": d["raw"].hex()}], source=source))
            return 1
        if m.kind == "onoff":
            return prop(2, 1, d["on"])
        if m.kind == "lightness":
            return prop(2, 2, round(d["lightness"] * 100 / 65535))
        if m.kind == "ctl":
            return prop(2, 2, round(d["lightness"] * 100 / 65535)) + prop(2, 3, d["temperature"])
        if m.kind == "ctl_temp":
            return prop(2, 3, d["temperature"])
        return 0
