"""Decoders for the gateway's internal MQTT payloads.

* :mod:`.zigbee` - lumi/Zigbee reports and command encoding.
* :mod:`.ble`    - MiBeacon BLE events (already decrypted by the gateway).
* :mod:`.catalog` - the XG3 per-model device catalog (Zigbee, BLE, Mesh), as data.
* :mod:`.semantics` - what each catalog converter means: values, actions, HA entity sets.

These turn raw broker payloads into :class:`unihome.core.types.PropValue` /
:class:`~unihome.core.types.Event`. Protocol facts were learned clean-room from
AlexxIT/XiaomiGateway3; the code here is original to UniHome.
"""
from __future__ import annotations

from . import ble, catalog, semantics, zigbee

__all__ = ["ble", "catalog", "semantics", "zigbee"]
