import asyncio
import base64
import struct

from unihome.transports.central_mips import mdns
from unihome.transports.central_mips.browser import OneShotBrowser, build_ptr_query

from .dnsbuild import compressed_response, profile, response


def test_parse_full_response():
    pkt = response("hub1", "xq-1.local", "127.0.0.1", 18883, {"profile": profile(0x14, 1234567)})
    [s] = mdns.merge_packets([pkt])
    assert s.instance == "hub1._miot-central._tcp.local"
    assert (s.host, s.port, s.address) == ("xq-1.local", 18883, "127.0.0.1")
    assert s.profile.is_primary and s.profile.did == "1234567" and s.profile.priority == 160


def test_compressed_names():
    [s] = mdns.merge_packets([compressed_response("127.0.0.2", 8883)])
    assert s.instance == "hub._miot-central._tcp.local"
    assert s.host == "xq-hb.local" and s.address == "127.0.0.2" and s.port == 8883


def test_pick_primary_over_backup_and_priority():
    a = response("bk", "b.local", "127.0.0.3", 1, {"profile": profile(0x04, 1, prio=200)})
    b = response("pr", "p.local", "127.0.0.4", 2, {"profile": profile(0x14, 2, prio=100)})
    hub = mdns.pick_hub(mdns.merge_packets([a, b]))
    assert hub.address == "127.0.0.4"
    # filter by home mid
    other = response("x", "x.local", "127.0.0.5", 3, {"profile": profile(0x14, 3, mid=b"\x02" * 8)})
    # a backup hub (role 2) is never picked, even when it is the only one of this home
    assert mdns.pick_hub(mdns.merge_packets([a, other]), uid_mid=b"\x01" * 8) is None
    c = response("y", "y.local", "127.0.0.7", 4, {"profile": profile(0x14, 4)})
    hub = mdns.pick_hub(mdns.merge_packets([a, other, c]), uid_mid=b"\x01" * 8)
    assert hub.address == "127.0.0.7"


def test_garbage_is_ignored():
    pkts = [b"", b"\x00" * 11, b"\x00" * 12 + b"\xff", struct.pack(">6H", 0, 0, 0, 1, 0, 0) + b"\xc0\x0c",
            response("ok", "o.local", "127.0.0.6", 5)]
    services = mdns.merge_packets(pkts)
    assert [s.address for s in services] == ["127.0.0.6"]
    assert mdns.decode_profile("!!!") is None
    assert mdns.decode_profile("AAAA") is None


def test_no_address_not_picked():
    pkt = response("h", "h.local", "127.0.0.1", 5)
    s = mdns.merge_packets([pkt])[0]
    s.addresses = []
    assert mdns.pick_hub([s]) is None


def test_query_is_question_only():
    q = build_ptr_query(mdns.SERVICE)
    _id, flags, qd, an, ns, ar = struct.unpack(">6H", q[:12])
    assert flags == 0 and (qd, an, ns, ar) == (1, 0, 0, 0)


async def test_one_shot_browser_on_loopback():
    """Fake responder on loopback; browser must query from an ephemeral port and answer nothing."""
    loop = asyncio.get_running_loop()
    seen = []
    answer = response("hub", "h.local", "127.0.0.1", 18883)

    class Responder(asyncio.DatagramProtocol):
        def connection_made(self, t):
            self.t = t

        def datagram_received(self, data, addr):
            seen.append((data, addr))
            self.t.sendto(answer, addr)

    tr, _ = await loop.create_datagram_endpoint(Responder, local_addr=("127.0.0.1", 0))
    port = tr.get_extra_info("sockname")[1]
    try:
        pkts = await OneShotBrowser(targets=[("127.0.0.1", port)], repeats=1).browse(mdns.SERVICE, 0.3)
    finally:
        tr.close()
    assert seen and all(addr[1] != 5353 for _, addr in seen)
    assert all(struct.unpack(">H", d[2:4])[0] & 0x8000 == 0 for d, _ in seen)  # queries only
    assert mdns.pick_hub(mdns.merge_packets(pkts)).port == 18883


def test_profile_layout_matches_hub():
    """did is u64 BE at [1:9]; group id is the reversed bytes [9:17]; role = byte20>>4; mqtt = byte22 bit1."""
    mid = bytes.fromhex("0807060504030201")
    big_did = 5_000_000_000  # does not fit in 32 bits
    p = mdns.decode_profile(profile(0x14, big_did, mid=mid))
    assert p.did == str(big_did) and p.group_id == "0102030405060708"
    assert p.role == 1 and p.is_primary and p.suite_mqtt and p.usable
    assert not mdns.decode_profile(profile(0x14, 1, mqtt=False)).usable
    assert not mdns.decode_profile(profile(0x14, 1, hub_role=2)).usable
    assert mdns.decode_profile(base64.b64encode(b"\x00" * 22).decode()) is None


def test_pick_by_group_id():
    a = response("a", "a.local", "127.0.0.8", 1, {"profile": profile(0x14, 1, mid=bytes(range(8)))})
    b = response("b", "b.local", "127.0.0.9", 2, {"profile": profile(0x14, 2, mid=bytes(range(1, 9)))})
    svcs = mdns.merge_packets([a, b])
    assert mdns.pick_hub(svcs, group_id="0807060504030201").address == "127.0.0.9"
    assert mdns.pick_hub(svcs, group_id="0706050403020100").address == "127.0.0.8"
    assert mdns.pick_hub(svcs, group_id="ff") is None
