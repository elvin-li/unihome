"""Official token-based Home Assistant WebSocket diagnostic and benchmark CLI for UniHome.

Authenticates exclusively with a Home Assistant Long-Lived Access Token supplied via
``--token-file PATH`` or ``UNIHOME_HA_TOKEN`` (fallback ``HA_TOKEN``).

Usage:
    python scripts/live_probe.py [--url http://127.0.0.1:8124] [--token-file PATH] [--json] [summary]
    python scripts/live_probe.py latency [--top 10] [--json]
    python scripts/live_probe.py cards [--json]
    python scripts/live_probe.py prop <did> <siid> <piid> [--json]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import statistics
import sys
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from unihome.cli._common import format_table  # noqa: E402

DEFAULT_URL = "http://127.0.0.1:8124"
DEFAULT_TIMEOUT = 15.0
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NO_TOKEN = 2

TOKEN_HELP = (
    "Missing Home Assistant Long-Lived Access Token.\n"
    "Create one in Home Assistant: Profile -> Security -> Long-Lived Access Tokens -> Create Token.\n"
    "Pass it via --token-file PATH or export UNIHOME_HA_TOKEN=<token> (fallback HA_TOKEN)."
)

_MODEL_SLUG_RE = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_-]+){2,}$", re.IGNORECASE)
_GENERIC_PLACEHOLDER_RE = re.compile(
    r"^(?:"
    r"(?:xiaomi[\s_.-]+)?(?:ble|mesh)[\s_.-]*(?:\d+|device)"
    r"|xiaomi\s+\d+\s*\([^)]+\)"
    r"|miot\s+ble/mesh\b.*"
    r"|xh_[0-9a-f]{8,}"
    r")$",
    re.IGNORECASE,
)

__all__ = [
    "DEFAULT_TIMEOUT",
    "DEFAULT_URL",
    "EXIT_ERROR",
    "EXIT_NO_TOKEN",
    "EXIT_OK",
    "HaWsClient",
    "ProbeAuthError",
    "ProbeError",
    "ProbeTokenError",
    "build_parser",
    "main",
    "probe_cards",
    "probe_latency",
    "probe_prop",
    "probe_summary",
    "resolve_token",
    "ws_url",
]


class ProbeError(Exception):
    """Base error raised by live_probe operations."""

    def __init__(self, message: str, code: int = EXIT_ERROR) -> None:
        super().__init__(message)
        self.code = code


class ProbeTokenError(ProbeError):
    """Raised when no valid token source is provided."""

    def __init__(self, message: str = TOKEN_HELP) -> None:
        super().__init__(message, code=EXIT_NO_TOKEN)


class ProbeAuthError(ProbeError):
    """Raised when Home Assistant rejects the WebSocket access token."""

    def __init__(self, message: str = "Home Assistant WebSocket authentication failed") -> None:
        super().__init__(message, code=EXIT_ERROR)


def resolve_token(
    token_file: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Read a Long-Lived Access Token strictly from --token-file or UNIHOME_HA_TOKEN / HA_TOKEN."""
    environ = os.environ if env is None else env
    if token_file:
        path = Path(token_file)
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ProbeTokenError(
                f"Cannot read token file ({type(exc).__name__}).\n{TOKEN_HELP}"
            ) from None
        if not raw:
            raise ProbeTokenError(f"Token file is empty.\n{TOKEN_HELP}")
        return raw

    for env_key in ("UNIHOME_HA_TOKEN", "HA_TOKEN"):
        val = (environ.get(env_key) or "").strip()
        if val:
            return val

    raise ProbeTokenError(TOKEN_HELP)


def ws_url(base_url: str) -> str:
    """Convert an HTTP(S) or WS(S) Home Assistant base URL into its /api/websocket URL."""
    raw = (base_url or DEFAULT_URL).strip()
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urlparse(raw)
    scheme_map = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}
    scheme = scheme_map.get(parsed.scheme.lower())
    if not scheme or not parsed.netloc:
        raise ProbeError(f"Invalid Home Assistant URL: {base_url!r}")
    path = parsed.path.rstrip("/")
    if not path.endswith("/api/websocket"):
        path = f"{path}/api/websocket"
    return urlunparse((scheme, parsed.netloc, path, "", "", ""))


class HaWsClient:
    """Minimal official Home Assistant WebSocket API client. Never logs or exposes the token."""

    __slots__ = ("_cmd_lock", "_id", "_own_session", "_session", "_timeout", "_token", "_url", "_ws")

    def __init__(
        self,
        url: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        clean_token = (token or "").strip()
        if not clean_token:
            raise ProbeTokenError(TOKEN_HELP)
        self._url = ws_url(url)
        self._token = clean_token
        self._timeout = timeout
        self._session = session
        self._own_session = session is None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._id = 0
        self._cmd_lock = asyncio.Lock()

    def __repr__(self) -> str:
        return f"HaWsClient(url={self._url!r})"

    async def __aenter__(self) -> HaWsClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def connect(self) -> None:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout))
        try:
            self._ws = await asyncio.wait_for(
                self._session.ws_connect(self._url, max_msg_size=32 * 1024 * 1024),
                timeout=self._timeout,
            )
            hello = await self._recv_json()
            if hello.get("type") != "auth_required":
                raise ProbeError(f"Unexpected WebSocket greeting type: {hello.get('type')!r}")
            await self._ws.send_json({"type": "auth", "access_token": self._token})
            auth_reply = await self._recv_json()
            reply_type = auth_reply.get("type")
            if reply_type == "auth_invalid":
                msg = str(auth_reply.get("message") or "invalid access token")
                raise ProbeAuthError(f"Authentication rejected by Home Assistant: {msg}")
            if reply_type != "auth_ok":
                raise ProbeError(f"Unexpected WebSocket auth response: {reply_type!r}")
        except BaseException as exc:
            await self.close()
            if isinstance(exc, ProbeError):
                raise
            raise ProbeError(f"Cannot connect to {self._url}: {type(exc).__name__}") from None

    async def close(self) -> None:
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        self._ws = None
        if self._own_session and self._session is not None:
            await self._session.close()
            self._session = None

    async def _recv_json(self) -> dict[str, Any]:
        if self._ws is None:
            raise ProbeError("WebSocket is not connected")
        msg = await asyncio.wait_for(self._ws.receive(), timeout=self._timeout)
        if msg.type == aiohttp.WSMsgType.TEXT:
            data = json.loads(msg.data)
            if not isinstance(data, dict):
                raise ProbeError("Malformed WebSocket JSON frame")
            return data
        if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
            raise ProbeError("WebSocket closed unexpectedly by server")
        raise ProbeError(f"Unexpected WebSocket frame type: {msg.type}")

    async def command(self, cmd_type: str, **payload: Any) -> Any:
        async with self._cmd_lock:
            if self._ws is None:
                raise ProbeError("WebSocket is not connected")
            self._id += 1
            req_id = self._id
            await self._ws.send_json({"id": req_id, "type": cmd_type, **payload})
            while True:
                reply = await self._recv_json()
                if reply.get("id") != req_id:
                    continue
                if reply.get("type") == "result":
                    if reply.get("success"):
                        return reply.get("result")
                    err = reply.get("error") if isinstance(reply.get("error"), dict) else {}
                    code = err.get("code") or "error"
                    message = err.get("message") or "command failed"
                    raise ProbeError(f"{cmd_type} failed ({code}): {message}")
                raise ProbeError(f"Unexpected reply type {reply.get('type')!r} for {cmd_type}")


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _fmt_ms(val: Any) -> str:
    return f"{float(val):.2f}" if _is_num(val) else "-"


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _active_devices(devices_payload: Any) -> list[dict[str, Any]]:
    raw = devices_payload.get("devices") if isinstance(devices_payload, dict) else []
    if not isinstance(raw, list):
        return []
    return [d for d in raw if isinstance(d, dict) and not d.get("excluded")]


def _placeholder_reason(name: str, *, did: str, model: str) -> str | None:
    clean = name.strip()
    if not clean:
        return "empty"
    if "_minet_" in clean.lower():
        return "_minet_"
    if did and clean == did:
        return "did_as_name"
    if (model and clean.lower() == model.lower()) or _MODEL_SLUG_RE.match(clean):
        return "model_slug"
    if _GENERIC_PLACEHOLDER_RE.match(clean):
        return "generic_placeholder"
    return None


async def probe_summary(
    url: str = DEFAULT_URL,
    token: str = "",
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Query unihome/status and unihome/devices and return overall health and transport rows."""
    async with HaWsClient(url, token, timeout=timeout, session=session) as client:
        status_raw, devices_raw = await asyncio.gather(
            client.command("unihome/status"),
            client.command("unihome/devices"),
        )
    status = status_raw if isinstance(status_raw, dict) else {}
    active = _active_devices(devices_raw)
    all_devs = (
        [d for d in devices_raw.get("devices", []) if isinstance(d, dict)]
        if isinstance(devices_raw, dict)
        else []
    )
    raw_counts = status.get("counts") if isinstance(status.get("counts"), dict) else {}
    dev_total = int(raw_counts["devices"]) if _is_num(raw_counts.get("devices")) else len(active)
    online = (
        int(raw_counts["online"])
        if _is_num(raw_counts.get("online"))
        else sum(1 for d in active if d.get("online"))
    )
    offline = (
        int(raw_counts["offline"])
        if _is_num(raw_counts.get("offline"))
        else max(0, dev_total - online)
    )
    entities = (
        int(raw_counts["entities"])
        if _is_num(raw_counts.get("entities"))
        else sum(len(d.get("entities") or []) for d in active)
    )
    excluded = (
        int(status["excluded"])
        if _is_num(status.get("excluded"))
        else sum(1 for d in all_devs if d.get("excluded"))
    )
    transports = []
    for tr in status.get("transports") or []:
        if not isinstance(tr, dict):
            continue
        rtt = round(float(tr["rtt_ms"]), 2) if _is_num(tr.get("rtt_ms")) else None
        transports.append(
            {
                "name": str(tr.get("name") or ""),
                "state": str(tr.get("state") or "unknown"),
                "devices": int(tr["devices"]) if _is_num(tr.get("devices")) else 0,
                "rtt_ms": rtt,
                "errors": int(tr["errors"]) if _is_num(tr.get("errors")) else 0,
            }
        )
    return {
        "version": str(status.get("version") or "unknown"),
        "counts": {
            "devices": dev_total,
            "online": online,
            "offline": offline,
            "entities": entities,
            "excluded": excluded,
        },
        "transports": transports,
    }


async def probe_latency(
    url: str = DEFAULT_URL,
    token: str = "",
    *,
    top: int = 10,
    timeout: float = DEFAULT_TIMEOUT,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Compute per-path p50_ms statistics across non-excluded devices and list top N slowest."""
    async with HaWsClient(url, token, timeout=timeout, session=session) as client:
        devices_raw = await client.command("unihome/devices")
    active = _active_devices(devices_raw)
    grouped: dict[str, list[float]] = defaultdict(list)
    with_latency: list[dict[str, Any]] = []
    missing_latency = 0

    for dev in active:
        p50 = dev.get("p50_ms")
        if not _is_num(p50):
            missing_latency += 1
            continue
        path_name = str(dev.get("path") or "none")
        val = float(p50)
        grouped[path_name].append(val)
        p95 = dev.get("p95_ms")
        with_latency.append(
            {
                "did": str(dev.get("did") or ""),
                "name": str(dev.get("name") or ""),
                "model": str(dev.get("model") or ""),
                "path": path_name,
                "p50_ms": round(val, 2),
                "p95_ms": round(float(p95), 2) if _is_num(p95) else None,
            }
        )

    paths: list[dict[str, Any]] = []
    by_path: dict[str, dict[str, Any]] = {}
    for path_name, samples in grouped.items():
        ordered = sorted(samples)
        stat = {
            "count": len(ordered),
            "min": round(ordered[0], 2),
            "median": round(float(statistics.median(ordered)), 2),
            "p95": round(_percentile(ordered, 0.95), 2),
            "max": round(ordered[-1], 2),
        }
        by_path[path_name] = stat
        paths.append({"path": path_name, **stat})
    paths.sort(key=lambda r: (r["median"], r["path"]))

    limit = max(0, int(top))
    slowest = sorted(
        with_latency,
        key=lambda d: (-d["p50_ms"], -(d["p95_ms"] or 0.0), d["did"]),
    )[:limit]

    return {
        "device_count": len(active),
        "sampled_count": len(with_latency),
        "missing_latency_count": missing_latency,
        "paths": paths,
        "by_path": by_path,
        "slowest": slowest,
    }


async def probe_cards(
    url: str = DEFAULT_URL,
    token: str = "",
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Audit non-excluded device cards for duplicates, room/offline gaps, placeholders, and badge.why."""
    async with HaWsClient(url, token, timeout=timeout, session=session) as client:
        devices_raw = await client.command("unihome/devices")
    active = _active_devices(devices_raw)

    by_room_name: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    unassigned_room: list[dict[str, Any]] = []
    offline: list[dict[str, Any]] = []
    placeholder_names: list[dict[str, Any]] = []
    raw_badge_why: list[dict[str, Any]] = []

    for dev in active:
        did = str(dev.get("did") or "")
        name = str(dev.get("name") or "").strip()
        model = str(dev.get("model") or "").strip()
        room = str(dev.get("room") or "").strip()

        if name:
            by_room_name[(room, name)].append(dev)
        if not room:
            unassigned_room.append({"did": did, "name": name, "model": model})
        if not bool(dev.get("online")):
            offline.append(
                {
                    "did": did,
                    "name": name,
                    "model": model,
                    "room": room or None,
                    "path": dev.get("path"),
                }
            )
        ph_reason = _placeholder_reason(name, did=did, model=model)
        if ph_reason is not None:
            placeholder_names.append(
                {
                    "did": did,
                    "name": name,
                    "model": model,
                    "reason": ph_reason,
                }
            )
        badge = dev.get("badge") if isinstance(dev.get("badge"), dict) else {}
        why = badge.get("why")
        if isinstance(why, dict) or (isinstance(why, str) and "{" in why):
            raw_badge_why.append(
                {
                    "did": did,
                    "name": name,
                    "why": json.dumps(why, ensure_ascii=False) if isinstance(why, dict) else why,
                }
            )

    duplicate_room_names = [
        {
            "room": room or None,
            "name": name,
            "count": len(group),
            "dids": [str(item.get("did") or "") for item in group],
        }
        for (room, name), group in sorted(by_room_name.items())
        if len(group) > 1
    ]

    clean = not (
        duplicate_room_names
        or unassigned_room
        or offline
        or placeholder_names
        or raw_badge_why
    )
    return {
        "total_cards": len(active),
        "clean": clean,
        "duplicate_room_names": duplicate_room_names,
        "unassigned_room": unassigned_room,
        "offline": offline,
        "placeholder_names": placeholder_names,
        "raw_badge_why": raw_badge_why,
    }


async def probe_prop(
    url: str = DEFAULT_URL,
    token: str = "",
    did: str = "",
    siid: int = 0,
    piid: int = 0,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Call unihome.get_property with return_response=True and measure round-trip rtt_ms."""
    if not str(did).strip() or int(siid) <= 0 or int(piid) <= 0:
        raise ProbeError("prop requires a non-empty <did> and positive <siid> <piid>")
    async with HaWsClient(url, token, timeout=timeout, session=session) as client:
        t0 = time.perf_counter()
        res = await client.command(
            "call_service",
            domain="unihome",
            service="get_property",
            service_data={"did": str(did), "siid": int(siid), "piid": int(piid)},
            return_response=True,
        )
        rtt_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    body: dict[str, Any] = {}
    if isinstance(res, dict):
        body = res.get("response") if isinstance(res.get("response"), dict) else res
    return {
        "did": str(body.get("did", did)),
        "siid": int(body.get("siid", siid)),
        "piid": int(body.get("piid", piid)),
        "value": body.get("value"),
        "code": body.get("code"),
        "source": body.get("source"),
        "rtt_ms": rtt_ms,
    }


def _render_summary(data: dict[str, Any]) -> str:
    c = data["counts"]
    lines = [
        f"UniHome version: {data['version']}",
        (
            f"Counts: devices={c['devices']} online={c['online']} "
            f"offline={c['offline']} entities={c['entities']} excluded={c['excluded']}"
        ),
    ]
    trs = data.get("transports") or []
    if trs:
        rows: list[Sequence[str]] = [("NAME", "STATE", "DEVICES", "RTT_MS", "ERRORS")]
        for tr in trs:
            rows.append(
                (
                    str(tr["name"]),
                    str(tr["state"]),
                    str(tr["devices"]),
                    _fmt_ms(tr["rtt_ms"]),
                    str(tr["errors"]),
                )
            )
        lines.append("")
        lines.append(format_table(rows))
    else:
        lines.append("Transports: (none)")
    return "\n".join(lines)


def _render_latency(data: dict[str, Any]) -> str:
    lines = [
        (
            f"Active devices: {data['device_count']} "
            f"(sampled: {data['sampled_count']}, missing_p50: {data['missing_latency_count']})"
        )
    ]
    paths = data.get("paths") or []
    if paths:
        prows: list[Sequence[str]] = [("PATH", "COUNT", "MIN", "MEDIAN", "P95", "MAX")]
        for p in paths:
            prows.append(
                (
                    str(p["path"]),
                    str(p["count"]),
                    _fmt_ms(p["min"]),
                    _fmt_ms(p["median"]),
                    _fmt_ms(p["p95"]),
                    _fmt_ms(p["max"]),
                )
            )
        lines.append("")
        lines.append(format_table(prows))
    slowest = data.get("slowest") or []
    if slowest:
        srows: list[Sequence[str]] = [("NAME", "MODEL", "PATH", "P50_MS", "P95_MS")]
        for dev in slowest:
            srows.append(
                (
                    str(dev["name"]),
                    str(dev["model"]),
                    str(dev["path"]),
                    _fmt_ms(dev["p50_ms"]),
                    _fmt_ms(dev["p95_ms"]),
                )
            )
        lines.append("")
        lines.append(format_table(srows))
    return "\n".join(lines)


def _render_cards(data: dict[str, Any]) -> str:
    lines = [
        f"Audited cards: {data['total_cards']} (clean={data['clean']})",
        f"Duplicate (room, name): {len(data['duplicate_room_names'])}",
    ]
    for item in data["duplicate_room_names"]:
        room_lbl = item["room"] or "<unassigned>"
        lines.append(f"  - ({room_lbl}, {item['name']}): x{item['count']} [{', '.join(item['dids'])}]")
    lines.append(f"Unassigned room: {len(data['unassigned_room'])}")
    for item in data["unassigned_room"]:
        lines.append(f"  - {item['did']} {item['name']} ({item['model']})")
    lines.append(f"Offline devices: {len(data['offline'])}")
    for item in data["offline"]:
        lines.append(f"  - {item['did']} {item['name']} ({item['model']})")
    lines.append(f"Placeholder names: {len(data['placeholder_names'])}")
    for item in data["placeholder_names"]:
        lines.append(f"  - {item['did']} {item['name']!r} [{item['reason']}] ({item['model']})")
    lines.append(f"Raw dict badge.why: {len(data['raw_badge_why'])}")
    for item in data["raw_badge_why"]:
        lines.append(f"  - {item['did']} {item['name']}: {item['why']}")
    return "\n".join(lines)


def _render_prop(data: dict[str, Any]) -> str:
    val_txt = json.dumps(data["value"], ensure_ascii=False)
    src = data.get("source") or "-"
    code = data.get("code")
    return (
        f"{data['did']} {data['siid']}.{data['piid']} = {val_txt} "
        f"(source={src}, code={code}, rtt_ms={_fmt_ms(data['rtt_ms'])})"
    )


def build_parser(env: Mapping[str, str] | None = None) -> argparse.ArgumentParser:
    environ = os.environ if env is None else env
    default_url = (environ.get("UNIHOME_HA_URL") or "").strip() or DEFAULT_URL

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--url", default=argparse.SUPPRESS, help=f"HA base URL (default {default_url})")
    shared.add_argument("--token-file", default=argparse.SUPPRESS, help="file containing HA Long-Lived Access Token")
    shared.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="output machine-readable JSON")
    shared.add_argument("--timeout", type=float, default=argparse.SUPPRESS, help="WebSocket timeout in seconds")

    parser = argparse.ArgumentParser(
        prog="live_probe.py",
        description="Home Assistant WebSocket diagnostic and benchmark CLI for UniHome.",
    )
    parser.add_argument("--url", default=default_url, help=f"HA base URL (env UNIHOME_HA_URL, default {DEFAULT_URL})")
    parser.add_argument("--token-file", default=None, help="file containing HA Long-Lived Access Token")
    parser.add_argument("--json", action="store_true", default=False, help="output machine-readable JSON")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="WebSocket timeout in seconds")

    sub = parser.add_subparsers(dest="cmd", required=False)
    sub.add_parser("summary", parents=[shared], help="status counts and transport health table")
    lat = sub.add_parser("latency", parents=[shared], help="per-path p50_ms stats and slowest devices")
    lat.add_argument("--top", type=int, default=10, help="number of slowest devices to list (default 10)")
    sub.add_parser("cards", parents=[shared], help="audit device cards for collisions, gaps, and raw strings")
    prp = sub.add_parser("prop", parents=[shared], help="read one MIoT property via unihome.get_property")
    prp.add_argument("did", help="device DID")
    prp.add_argument("siid", type=int, help="MIoT service IID")
    prp.add_argument("piid", type=int, help="MIoT property IID")
    return parser


async def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.cmd or "summary"

    try:
        token = resolve_token(args.token_file)
    except ProbeTokenError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code

    try:
        if cmd == "summary":
            data = await probe_summary(args.url, token, timeout=args.timeout)
            rendered = _render_summary(data)
        elif cmd == "latency":
            data = await probe_latency(args.url, token, top=args.top, timeout=args.timeout)
            rendered = _render_latency(data)
        elif cmd == "cards":
            data = await probe_cards(args.url, token, timeout=args.timeout)
            rendered = _render_cards(data)
        elif cmd == "prop":
            data = await probe_prop(
                args.url,
                token,
                args.did,
                args.siid,
                args.piid,
                timeout=args.timeout,
            )
            rendered = _render_prop(data)
        else:  # pragma: no cover
            raise ProbeError(f"Unknown subcommand: {cmd}", EXIT_NO_TOKEN)
    except ProbeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return exc.code

    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(rendered)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
