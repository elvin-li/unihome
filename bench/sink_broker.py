"""Minimal MQTT 3.1.1 sink broker for the fan-out bench. Runs as its own process.

It only counts and times PUBLISH packets so that its CPU does not pollute the daemon's
numbers. Payloads of ``.../state`` topics are parsed as a float "sent at" monotonic time
(``time.monotonic()`` is system-wide on macOS and Linux), giving per-message latency.

Protocol on stdin/stdout (one JSON per line):
    out:  {"ready": port}
    in :  "reset"   -> clear counters       out: {"ok": 1}
    in :  "report"  -> out: {"n":..., "lat_ms": {...}, "cpu_s":..., "rss_mb":...}
    in :  "quit"
Binds 127.0.0.1 only.
"""
from __future__ import annotations

import asyncio
import json
import os
import resource
import struct
import sys
import time
from array import array

CONNECT, CONNACK, PUBLISH, PUBACK, SUBSCRIBE, SUBACK, PINGREQ, PINGRESP, DISCONNECT = 1, 2, 3, 4, 8, 9, 12, 13, 14


class Stats:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.n = 0
        self.n_state = 0
        self.lat = array("d")
        self.bytes = 0


STATS = Stats()


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    buf = bytearray()
    mono = time.monotonic
    try:
        while True:
            data = await reader.read(262144)
            if not data:
                return
            now = mono()
            buf += data
            out = bytearray()
            pos, end = 0, len(buf)
            while end - pos >= 2:
                first = buf[pos]
                mult, length, i, complete = 1, 0, pos + 1, False
                while i < end and i - pos <= 4:
                    b = buf[i]
                    i += 1
                    length += (b & 0x7F) * mult
                    mult *= 128
                    if not b & 0x80:
                        complete = True
                        break
                if not complete or end - i < length:
                    break
                body = bytes(buf[i:i + length])
                pos = i + length
                ptype = first >> 4
                if ptype == PUBLISH:
                    STATS.n += 1
                    STATS.bytes += length
                    tlen = struct.unpack_from("!H", body, 0)[0]
                    topic = body[2:2 + tlen]
                    p = 2 + tlen
                    qos = (first >> 1) & 3
                    if qos:
                        out += bytes([PUBACK << 4, 2]) + body[p:p + 2]
                        p += 2
                    if topic.endswith(b"/state"):
                        try:
                            STATS.lat.append((now - float(body[p:])) * 1000.0)
                            STATS.n_state += 1
                        except ValueError:
                            pass
                elif ptype == CONNECT:
                    out += bytes([CONNACK << 4, 2, 0, 0])
                elif ptype == SUBSCRIBE:
                    pid = body[:2]
                    p, codes = 2, bytearray()
                    while p < len(body):
                        n = struct.unpack_from("!H", body, p)[0]
                        p += 3 + n
                        codes.append(0)
                    out += bytes([SUBACK << 4, 2 + len(codes)]) + pid + codes
                elif ptype == PINGREQ:
                    out += bytes([PINGRESP << 4, 0])
                elif ptype == DISCONNECT:
                    return
            del buf[:pos]
            if out:
                writer.write(bytes(out))
                await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()


def _rss_mb() -> float:
    v = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(v / (1024.0 * 1024.0) if sys.platform == "darwin" else v / 1024.0, 1)


def _report() -> dict:
    s = sorted(STATS.lat)
    n = len(s)

    def q(p: float) -> float:
        return round(s[min(n - 1, int(p * (n - 1) + 0.5))], 4) if n else float("nan")

    lat = {"n": n, "p50": q(0.5), "p90": q(0.9), "p99": q(0.99), "max": round(s[-1], 4) if n else float("nan")}
    ru = resource.getrusage(resource.RUSAGE_SELF)
    return {"n": STATS.n, "n_state": STATS.n_state, "lat_ms": lat, "bytes": STATS.bytes,
            "cpu_s": round(ru.ru_utime + ru.ru_stime, 3), "rss_mb": _rss_mb()}


async def main() -> None:
    server = await asyncio.start_server(handle, "127.0.0.1", 0, limit=1 << 20)
    port = server.sockets[0].getsockname()[1]
    print(json.dumps({"ready": port}), flush=True)
    loop = asyncio.get_running_loop()
    rd = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(rd), sys.stdin)
    while True:
        line = (await rd.readline()).decode().strip()
        if not line or line == "quit":
            break
        if line == "reset":
            STATS.reset()
            print(json.dumps({"ok": 1}), flush=True)
        elif line == "report":
            print(json.dumps(_report()), flush=True)
    server.close()
    os._exit(0)


if __name__ == "__main__":
    asyncio.run(main())
