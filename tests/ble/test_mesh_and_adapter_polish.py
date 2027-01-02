"""Pure unit tests for MeshDecoder RX segment ACK helper and BleAdapter._publish_mesh unification."""
from __future__ import annotations

import struct
import time

from unihome.ble import adapter as adapter_mod
from unihome.ble import mesh as mesh_mod
from unihome.core.bus import PROP, EventBus
from unihome.core.types import PropValue


def test_mesh_decoder_rx_seg_ack_partial_and_complete() -> None:
    net_key = bytes.fromhex("00112233445566778899aabbccddeeff")
    app_key = bytes.fromhex("ffeeddccbbaa99887766554433221100")
    seq_box = [100]

    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    dec = mesh_mod.MeshDecoder(net_key, app_key, iv_index=5, own_address=0x0001, next_seq=_next_seq)

    # Build a 2-segment access message (>11B payload so build_access_pdus segments it).
    payload = mesh_mod.OP_MIOT_STATUS + bytes([2, 1, 1, 0, 0, 0, 7, 1, 9, 9, 9, 9])
    pdus, _used = mesh_mod.build_access_pdus(
        net_key=net_key,
        app_key=app_key,
        iv_index=5,
        seq=50,
        src=0x0010,
        dst=0x0001,
        access=payload,
        ttl=7,
    )
    assert len(pdus) >= 2

    # Feed only the first segment, age it past _SEG_PARTIAL_ACK_AFTER_S, and expect a partial ACK.
    assert dec.ingest_network_pdu(pdus[0]) == []
    seg = next(iter(dec._segs.values()))
    seg.created_at = time.monotonic() - (mesh_mod._SEG_PARTIAL_ACK_AFTER_S + 0.5)
    partial_acks = dec.pop_pending_segment_acks()
    assert len(partial_acks) == 1
    assert dec.ack_target_for(partial_acks[0]) == 0x0010
    ack_net = mesh_mod.decrypt_network_pdu(partial_acks[0], net_key, 5)
    assert ack_net is not None and ack_net.ctl is True and ack_net.dst == 0x0010
    block_ack_partial = struct.unpack_from(">I", ack_net.transport_pdu, 3)[0]
    assert block_ack_partial == 0b01

    # Feed remaining segments to complete reassembly and emit full block ACK.
    msgs: list[mesh_mod.MeshMessage] = []
    for pdu in pdus[1:]:
        msgs.extend(dec.ingest_network_pdu(pdu))
    assert len(msgs) == 1
    full_acks = dec.pop_pending_segment_acks()
    assert len(full_acks) == 1
    ack_full = mesh_mod.decrypt_network_pdu(full_acks[0], net_key, 5)
    assert ack_full is not None and ack_full.ctl is True
    expected_full_mask = (1 << len(pdus)) - 1
    assert struct.unpack_from(">I", ack_full.transport_pdu, 3)[0] == expected_full_mask


def test_ble_adapter_publish_mesh_lightness_and_ctl_unified() -> None:
    bus = EventBus()
    published: list[PropValue] = []
    bus.subscribe(PROP, lambda pv: published.append(pv))

    ad = adapter_mod.BleAdapter(bus)
    node = adapter_mod.MeshNode(did="did_light", address=0x0020, model="yeelink.light.mesh")

    # 1. Normal u16 lightness updates _last_mesh_bri and publishes (2, 2)
    n1 = ad._publish_mesh(node, mesh_mod.MeshMessage(0x0020, 0x0001, "lightness", {"lightness": 32768}), None)
    assert n1 == 1
    assert published[-1].key.siid == 2 and published[-1].key.piid == 2
    assert published[-1].value == 50

    # 2. Spurious 1..100 lightness without target_lightness is suppressed for lightness
    n2 = ad._publish_mesh(node, mesh_mod.MeshMessage(0x0020, 0x0001, "lightness", {"lightness": 10}), None)
    assert n2 == 0

    # 3. Same spurious lightness inside ctl suppresses (2, 2) but still publishes temperature (2, 3)
    n3 = ad._publish_mesh(
        node,
        mesh_mod.MeshMessage(0x0020, 0x0001, "ctl", {"lightness": 10, "temperature": 4000}),
        None,
    )
    assert n3 == 1
    assert published[-1].key.siid == 2 and published[-1].key.piid == 3 and published[-1].value == 4000

    # 4. Valid u16 ctl publishes both (2, 2) and (2, 3)
    n4 = ad._publish_mesh(
        node,
        mesh_mod.MeshMessage(0x0020, 0x0001, "ctl", {"lightness": 65535, "temperature": 5000}),
        None,
    )
    assert n4 == 2
    assert [(pv.key.siid, pv.key.piid, pv.value) for pv in published[-2:]] == [
        (2, 2, 100),
        (2, 3, 5000),
    ]
