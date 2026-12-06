"""Deterministic BLE & BLE Mesh microbenchmarks and 4-proxy dedup accuracy suite.

Usage::

    python -m bench.ble_mesh [--quick] [--json [FILE]]
"""
from __future__ import annotations

import argparse
import gc
import json
import random
import struct
import sys
import time
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from unihome.ble.adapter import BleAdapter, BleKeyInfo, BleSettings, CachedKeyProvider
from unihome.ble.bthome import BTHOME_V2_UUID16, parse_bthome
from unihome.ble.mesh import (
    OP_MIOT_STATUS,
    MeshDecoder,
    decrypt_network_pdu,
)
from unihome.ble.mibeacon import (
    build_frame,
    decrypt_payload,
    parse_frame,
    parse_objects,
)
from unihome.core.bus import EventBus

from .common import env_info, peak_rss_mb, rss_mb

# Pre-computed deterministic test material (never touches real hardware or network).
_KEY_16 = bytes.fromhex("00112233445566778899aabbccddeeff")
_KEY_12 = bytes.fromhex("00112233445566778899aabb")
_NET_KEY = bytes.fromhex("7dd7364cd842ad18c17c2b820c84c3d6")
_APP_KEY = bytes.fromhex("63964771734fbd76e3b40519d1d94a48")
_MAC_BASE = "A4:C1:38:10:00:{:02X}"

# MiBeacon object: eid=0x1004 (temperature), len=2, 24.5 C (245 = 0x00F5)
_MI_OBJECTS = b"\x04\x10\x02\xf5\x00"
# BTHome v2 objects: temperature 25.06 C (0x02, 0x09CA) + humidity 50.55% (0x03, 0x13BF)
_BTHOME_OBJECTS = b"\x02\xca\x09\x03\xbf\x13"
_MIOT_ACCESS = OP_MIOT_STATUS + b"\x02\x01\x01"


def _build_bthome_v2_encrypted(mac: str, key: bytes, counter: int) -> bytes:
    """Build an encrypted BTHome v2 (0xFCD2) payload without MAC field."""
    dev_info = 0x41  # version=2 (0b010 << 5) | encrypted=1
    mac_be = bytes.fromhex(mac.replace(":", ""))
    cnt_bytes = struct.pack("<I", counter)
    nonce = mac_be + struct.pack("<HB", BTHOME_V2_UUID16, dev_info) + cnt_bytes
    enc = AESCCM(key, tag_length=4).encrypt(nonce, _BTHOME_OBJECTS, None)
    return bytes([dev_info]) + enc[:-4] + cnt_bytes + enc[-4:]


def _bench_loop(fn: Any, n: int, warmup: int) -> tuple[float, float]:
    """Run *fn()* *n* times after *warmup* and return ``(wall_s, cpu_s)``."""
    for _ in range(warmup):
        fn()
    w0 = time.perf_counter()
    c0 = time.process_time()
    for _ in range(n):
        fn()
    return time.perf_counter() - w0, time.process_time() - c0


def bench_mibeacon_v5(n: int = 4000, warmup: int = 200) -> dict[str, Any]:
    """Benchmark MiBeacon v5 AES-CCM parse + decrypt + object decode."""
    mac = _MAC_BASE.format(1)
    pool = [
        build_frame(
            version=5,
            product_id=0x055B,
            frame_cnt=i & 0xFF,
            ext_cnt=i >> 8,
            mac=mac,
            objects=_MI_OBJECTS,
            bindkey=_KEY_16,
        )
        for i in range(64)
    ]
    idx = 0
    mask = 63

    def _one() -> None:
        nonlocal idx
        raw = pool[idx & mask]
        idx += 1
        frame = parse_frame(raw)
        plain, _cnt = decrypt_payload(frame, _KEY_16)
        objs = parse_objects(plain)
        assert len(objs) == 1

    wall_s, cpu_s = _bench_loop(_one, n, warmup)
    return {
        "frames": n,
        "wall_s": round(wall_s, 4),
        "us_per_frame": round((wall_s * 1e6) / n, 2),
        "cpu_us_per_frame": round((cpu_s * 1e6) / n, 2),
        "frames_per_s": round(n / wall_s, 1),
    }


def bench_mibeacon_v3(n: int = 4000, warmup: int = 200) -> dict[str, Any]:
    """Benchmark MiBeacon v3 legacy AES-CTR parse + decrypt + object decode."""
    mac = _MAC_BASE.format(2)
    pool = [
        build_frame(
            version=3,
            product_id=0x01AA,
            frame_cnt=i & 0xFF,
            ext_cnt=i >> 8,
            mac=mac,
            objects=_MI_OBJECTS,
            bindkey=_KEY_12,
        )
        for i in range(64)
    ]
    idx = 0
    mask = 63

    def _one() -> None:
        nonlocal idx
        raw = pool[idx & mask]
        idx += 1
        frame = parse_frame(raw)
        plain, _cnt = decrypt_payload(frame, _KEY_12)
        objs = parse_objects(plain)
        assert len(objs) == 1

    wall_s, cpu_s = _bench_loop(_one, n, warmup)
    return {
        "frames": n,
        "wall_s": round(wall_s, 4),
        "us_per_frame": round((wall_s * 1e6) / n, 2),
        "cpu_us_per_frame": round((cpu_s * 1e6) / n, 2),
        "frames_per_s": round(n / wall_s, 1),
    }


def bench_bthome_v2(n: int = 4000, warmup: int = 200) -> dict[str, Any]:
    """Benchmark encrypted BTHome v2 (0xFCD2) AES-CCM decrypt + decode."""
    mac = _MAC_BASE.format(3)
    pool = [_build_bthome_v2_encrypted(mac, _KEY_16, i + 1) for i in range(64)]
    idx = 0
    mask = 63

    def _one() -> None:
        nonlocal idx
        payload = pool[idx & mask]
        idx += 1
        frame = parse_bthome(BTHOME_V2_UUID16, payload, mac=mac, bindkey=_KEY_16)
        assert len(frame.measurements) == 2

    wall_s, cpu_s = _bench_loop(_one, n, warmup)
    return {
        "frames": n,
        "wall_s": round(wall_s, 4),
        "us_per_frame": round((wall_s * 1e6) / n, 2),
        "cpu_us_per_frame": round((cpu_s * 1e6) / n, 2),
        "frames_per_s": round(n / wall_s, 1),
    }


def bench_ble_mesh(n: int = 2000, warmup: int = 100) -> dict[str, Any]:
    """Benchmark BLE Mesh ``decrypt_network_pdu`` and full ``ingest_network_pdu``."""
    iv_index = 0x12345678
    tx = MeshDecoder(_NET_KEY, _APP_KEY, iv_index=iv_index, own_address=0x0100)
    rx_net = MeshDecoder(_NET_KEY, _APP_KEY, iv_index=iv_index, own_address=0x0001)
    rx_ingest = MeshDecoder(_NET_KEY, _APP_KEY, iv_index=iv_index, own_address=0x0001)

    total = warmup + n
    pdus: list[bytes] = []
    for seq in range(1, total + 1):
        built, _used = tx.build_access_pdus(0xFFFF, _MIOT_ACCESS, seq=seq)
        pdus.append(built[0])

    # Warmup + measured decrypt_network_pdu using cached MeshDecoder keys/ciphers.
    for i in range(warmup):
        pdu_obj = decrypt_network_pdu(
            pdus[i],
            _NET_KEY,
            iv_index,
            _k2=rx_net._net_k2,
            _priv_enc=rx_net._priv_enc,
            _ccm=rx_net._net_ccm,
        )
        assert pdu_obj is not None

    w0 = time.perf_counter()
    c0 = time.process_time()
    for i in range(warmup, total):
        pdu_obj = decrypt_network_pdu(
            pdus[i],
            _NET_KEY,
            iv_index,
            _k2=rx_net._net_k2,
            _priv_enc=rx_net._priv_enc,
            _ccm=rx_net._net_ccm,
        )
        assert pdu_obj is not None
    net_wall_s = time.perf_counter() - w0
    net_cpu_s = time.process_time() - c0

    # Warmup + measured ingest_network_pdu (network + access decrypt + replay window + decode).
    for i in range(warmup):
        msgs = rx_ingest.ingest_network_pdu(pdus[i])
        assert len(msgs) == 1

    w1 = time.perf_counter()
    c1 = time.process_time()
    for i in range(warmup, total):
        msgs = rx_ingest.ingest_network_pdu(pdus[i])
        assert len(msgs) == 1
    ing_wall_s = time.perf_counter() - w1
    ing_cpu_s = time.process_time() - c1

    return {
        "pdus": n,
        "decrypt_network_pdu": {
            "wall_s": round(net_wall_s, 4),
            "us_per_pdu": round((net_wall_s * 1e6) / n, 2),
            "cpu_us_per_pdu": round((net_cpu_s * 1e6) / n, 2),
            "pdus_per_s": round(n / net_wall_s, 1),
        },
        "ingest_network_pdu": {
            "wall_s": round(ing_wall_s, 4),
            "us_per_pdu": round((ing_wall_s * 1e6) / n, 2),
            "cpu_us_per_pdu": round((ing_cpu_s * 1e6) / n, 2),
            "pdus_per_s": round(n / ing_wall_s, 1),
            "undecryptable": rx_ingest.stats["undecryptable"],
            "replayed": rx_ingest.stats["replayed"],
        },
    }


def bench_multi_proxy_dedup(
    *,
    n_devices: int = 20,
    frames_per_device: int = 50,
    jitter_window: int = 8,
    target_rate_adv_per_s: int = 2000,
) -> dict[str, Any]:
    """Benchmark 4-proxy RSSI dedup + 64-bit sliding replay window under out-of-order jitter."""
    proxies = (
        ("proxy-living", -51),
        ("proxy-hall", -63),
        ("proxy-study", -74),
        ("proxy-bed", -82),
    )
    keys = [
        BleKeyInfo(
            mac=_MAC_BASE.format(10 + i),
            bindkey=_KEY_16,
            did=f"ble_bench_{i}",
            model="miaomiaoce.sensor_ht.t2",
            name=f"Bench Sensor {i}",
        )
        for i in range(n_devices)
    ]

    # Pre-generate deterministic encrypted MiBeacon v5 frames and replicate across 4 proxies.
    ordered_advs: list[tuple[bytes, int, str]] = []
    for seq in range(1, frames_per_device + 1):
        for kinfo in keys:
            raw = build_frame(
                version=5,
                product_id=0x055B,
                frame_cnt=seq & 0xFF,
                ext_cnt=seq >> 8,
                mac=kinfo.mac,
                objects=_MI_OBJECTS,
                bindkey=_KEY_16,
            )
            for proxy_name, rssi in proxies:
                ordered_advs.append((raw, rssi, proxy_name))

    # Apply deterministic bounded out-of-order jitter within the 64-bit sliding window.
    rng = random.Random(42)
    stride = n_devices * len(proxies)
    block = jitter_window * stride
    jittered: list[tuple[bytes, int, str]] = list(ordered_advs)
    for start in range(0, len(jittered), block):
        end = min(len(jittered), start + block)
        chunk = jittered[start:end]
        rng.shuffle(chunk)
        jittered[start:end] = chunk

    bus = EventBus()
    adapter = BleAdapter(bus, CachedKeyProvider(keys), BleSettings(publish_rssi=False))
    # Warm device cache + cryptography objects cleanly before measuring burst RSS & CPU.
    warm_mac = keys[0].mac
    warm_raw = build_frame(
        version=5,
        product_id=0x055B,
        frame_cnt=0,
        ext_cnt=0,
        mac=warm_mac,
        objects=_MI_OBJECTS,
        bindkey=_KEY_16,
    )
    adapter.ingest_mibeacon(warm_raw, -51, source_node="proxy-living")
    adapter.forget_cache()
    adapter.stats.update({k: 0 for k in adapter.stats})

    gc.collect()
    rss_before = rss_mb()
    w0 = time.perf_counter()
    c0 = time.process_time()
    published_events = 0
    ingest = adapter.ingest_mibeacon
    for raw, rssi, proxy_name in jittered:
        published_events += ingest(raw, rssi, source_node=proxy_name)
    wall_s = time.perf_counter() - w0
    cpu_s = time.process_time() - c0
    rss_after = rss_mb()

    unique_frames = n_devices * frames_per_device
    total_advs = len(jittered)
    false_drops = max(0, unique_frames - published_events)
    best_ok = sum(
        1
        for kinfo in keys
        if (bp := adapter.best_proxy(kinfo.mac)) is not None and bp[0] == proxies[0][0]
    )
    cpu_us_per_adv = (cpu_s * 1e6) / total_advs
    wall_us_per_adv = (wall_s * 1e6) / total_advs

    return {
        "proxies": len(proxies),
        "devices": n_devices,
        "frames_per_device": frames_per_device,
        "jitter_window": jitter_window,
        "target_rate_adv_per_s": target_rate_adv_per_s,
        "total_advs": total_advs,
        "unique_frames": unique_frames,
        "published_frames": published_events,
        "duplicates_suppressed": adapter.stats["duplicate"],
        "false_drops": false_drops,
        "best_proxy_accuracy": round(best_ok / n_devices, 4),
        "wall_s": round(wall_s, 4),
        "wall_us_per_adv": round(wall_us_per_adv, 2),
        "cpu_us_per_adv": round(cpu_us_per_adv, 2),
        "achieved_adv_per_s": round(total_advs / wall_s, 1),
        "cpu_pct_at_2000_adv_s": round((cpu_us_per_adv * target_rate_adv_per_s) / 1e4, 2),
        "rss_before_mb": rss_before,
        "rss_after_mb": rss_after,
        "rss_delta_mb": round(max(0.0, rss_after - rss_before), 2),
    }


def run_all(*, quick: bool = False) -> dict[str, Any]:
    """Run all BLE & BLE Mesh microbenchmarks and return a JSON-serializable report."""
    v5_n, v5_w = (600, 50) if quick else (4000, 200)
    mesh_n, mesh_w = (400, 40) if quick else (2000, 100)
    dedup_cfg = (
        {"n_devices": 10, "frames_per_device": 25, "jitter_window": 8}
        if quick
        else {"n_devices": 20, "frames_per_device": 50, "jitter_window": 8}
    )

    mibeacon_v5 = bench_mibeacon_v5(v5_n, v5_w)
    mibeacon_v3 = bench_mibeacon_v3(v5_n, v5_w)
    bthome_v2 = bench_bthome_v2(v5_n, v5_w)
    ble_mesh = bench_ble_mesh(mesh_n, mesh_w)
    multi_proxy = bench_multi_proxy_dedup(**dedup_cfg)

    net_us = ble_mesh["decrypt_network_pdu"]["us_per_pdu"]
    ing_us = ble_mesh["ingest_network_pdu"]["us_per_pdu"]

    return {
        "env": env_info(),
        "quick": quick,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mibeacon_v5": mibeacon_v5,
        "mibeacon_v3": mibeacon_v3,
        "bthome_v2": bthome_v2,
        "ble_mesh": ble_mesh,
        "multi_proxy_dedup": multi_proxy,
        "comparison": {
            "v5_vs_v3_ratio": round(mibeacon_v5["us_per_frame"] / max(0.01, mibeacon_v3["us_per_frame"]), 2),
            "bthome_vs_v5_ratio": round(bthome_v2["us_per_frame"] / max(0.01, mibeacon_v5["us_per_frame"]), 2),
            "mesh_ingest_overhead_us": round(ing_us - net_us, 2),
            "mesh_ingest_vs_net_ratio": round(ing_us / max(0.01, net_us), 2),
            "dedup_zero_false_drops": multi_proxy["false_drops"] == 0,
            "dedup_cpu_headroom_pct_at_2000_adv_s": round(max(0.0, 100.0 - multi_proxy["cpu_pct_at_2000_adv_s"]), 2),
        },
        "peak_rss_mb": peak_rss_mb(),
    }


def _format_table(res: dict[str, Any]) -> str:
    """Format a compact human-readable comparison table above the JSON summary."""
    v5 = res["mibeacon_v5"]
    v3 = res["mibeacon_v3"]
    bt = res["bthome_v2"]
    mn = res["ble_mesh"]["decrypt_network_pdu"]
    mi = res["ble_mesh"]["ingest_network_pdu"]
    mesh_n = res["ble_mesh"]["pdus"]
    mp = res["multi_proxy_dedup"]
    lines = [
        "BLE & BLE Mesh Benchmark Summary",
        "-" * 72,
        f"{'Workload':<36} {'us/op':>10} {'ops/s':>12} {'Extra':>12}",
        "-" * 72,
        f"{'MiBeacon v5 (AES-CCM)':<36} {v5['us_per_frame']:>10.2f} {v5['frames_per_s']:>12.1f} {'n=' + str(v5['frames']):>12}",
        f"{'MiBeacon v3 (Legacy CTR)':<36} {v3['us_per_frame']:>10.2f} {v3['frames_per_s']:>12.1f} {'n=' + str(v3['frames']):>12}",
        f"{'BTHome v2 (AES-CCM)':<36} {bt['us_per_frame']:>10.2f} {bt['frames_per_s']:>12.1f} {'n=' + str(bt['frames']):>12}",
        f"{'Mesh decrypt_network_pdu':<36} {mn['us_per_pdu']:>10.2f} {mn['pdus_per_s']:>12.1f} {'n=' + str(mesh_n):>12}",
        f"{'Mesh ingest_network_pdu':<36} {mi['us_per_pdu']:>10.2f} {mi['pdus_per_s']:>12.1f} {'replayed=' + str(mi['replayed']):>12}",
        (
            f"{'4-Proxy Dedup + 64b Replay':<36} {mp['cpu_us_per_adv']:>10.2f} "
            f"{mp['achieved_adv_per_s']:>12.1f} {'drops=' + str(mp['false_drops']):>12}"
        ),
        "-" * 72,
        (
            f"4-Proxy Accuracy: best_proxy={mp['best_proxy_accuracy'] * 100:.1f}% | "
            f"false_drops={mp['false_drops']} | "
            f"CPU @ 2000 adv/s={mp['cpu_pct_at_2000_adv_s']:.2f}% | "
            f"RSS delta={mp['rss_delta_mb']:.2f} MiB"
        ),
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.ble_mesh", description=__doc__)
    ap.add_argument("--quick", action="store_true", help="smaller iteration counts (smoke run)")
    ap.add_argument(
        "--json",
        nargs="?",
        const="-",
        default=None,
        metavar="FILE",
        help="emit pure JSON (to stdout when FILE omitted, or write to FILE)",
    )
    args = ap.parse_args(argv)
    res = run_all(quick=args.quick)
    text = json.dumps(res, indent=2)
    if args.json == "-":
        print(text)
    elif args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"wrote {args.json}", file=sys.stderr)
    else:
        print(_format_table(res))
        print()
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
