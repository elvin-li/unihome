"""``unihome`` command line.

``run`` starts the daemon. ``devices|get|set|action|latency`` are thin clients of
the daemon's HTTP API (default http://127.0.0.1:8099). ``root-plan`` only prints a
dry-run plan; it never opens a connection to anything.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import logging
import os
import sys
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlencode

import aiohttp

from unihome.cli import migrate_cmd
from unihome.cli._common import emit_output, format_table
from unihome.core.types import is_write_ok
from unihome.daemon.config import ConfigError, default_path, load_config
from unihome.daemon.http_api import is_loopback

DEFAULT_URL = "http://127.0.0.1:8099"
EXIT_OK, EXIT_API, EXIT_USAGE = 0, 1, 2


class CliError(Exception):
    def __init__(self, message: str, code: int = EXIT_API) -> None:
        super().__init__(message)
        self.code = code


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="unihome", description="UniHome local-first MIoT control")
    sub = p.add_subparsers(dest="cmd", required=True)

    def client(name: str, help_: str) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("--url", default=os.environ.get("UNIHOME_URL", DEFAULT_URL),
                        help=f"daemon API base URL (env UNIHOME_URL, default {DEFAULT_URL})")
        sp.add_argument("--json", action="store_true", help="print raw JSON")
        sp.add_argument("--timeout", type=float, default=15.0)
        return sp

    r = sub.add_parser("run", help="start the daemon")
    r.add_argument("-c", "--config", help="JSON config file (default: $UNIHOME_CONFIG, /config/unihome.json or ./unihome.json; missing file = defaults plus env)")
    r.add_argument("--demo", action="store_true", help="use in-memory fake devices; touches nothing real")
    r.add_argument("--log-level", help="override log_level")

    client("devices", "list devices")
    g = client("get", "read one property")
    g.add_argument("did")
    g.add_argument("siid", type=int)
    g.add_argument("piid", type=int)
    s = client("set", "write one property")
    s.add_argument("did")
    s.add_argument("siid", type=int)
    s.add_argument("piid", type=int)
    s.add_argument("value", help="JSON value (true, 42, \"text\"); otherwise taken as a string")
    a = client("action", "call an action")
    a.add_argument("did")
    a.add_argument("siid", type=int)
    a.add_argument("aiid", type=int)
    a.add_argument("params", nargs="*", help="JSON values")
    client("latency", "show per-transport health and round-trip times")

    rp = sub.add_parser("root-plan", help="print the dry-run plan for rooting a gateway (never connects)")
    rp.add_argument("--host", required=True, help="gateway address (only printed, never contacted)")
    rp.add_argument("--model", default="", help="gateway model, e.g. lumi.gateway.mgl03")
    migrate_cmd.register_parser(sub)
    return p


def parse_value(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


# ---- client side -----------------------------------------------------------

async def _call(args: argparse.Namespace, method: str, path: str, *,
                params: list[tuple[str, str]] | None = None, body: Any = None) -> Any:
    token = os.environ.get("UNIHOME_TOKEN") or os.environ.get("UNIHOME_HTTP_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    url = args.url.rstrip("/") + path + (("?" + urlencode(params)) if params else "")
    timeout = aiohttp.ClientTimeout(total=args.timeout)
    try:
        async with (
            aiohttp.ClientSession(timeout=timeout, headers=headers) as sess,
            sess.request(method, url, json=body) as resp,
        ):
            try:
                data = await resp.json(content_type=None)
            except ValueError:
                data = {"error": f"HTTP {resp.status}"}
            if resp.status >= 400:
                msg = data.get("error") if isinstance(data, dict) else None
                raise CliError(f"daemon answered {resp.status}: {msg or 'error'}")
            return data
    except (TimeoutError, aiohttp.ClientError, OSError) as exc:
        raise CliError(f"cannot reach daemon at {args.url}: {type(exc).__name__}", EXIT_USAGE) from None


def _print(args: argparse.Namespace, data: Any, table: str | None = None) -> None:
    emit_output(args.json, data, table)


def _fmt_devices(devs: list[dict[str, Any]]) -> str:
    rows = [("DID", "MODEL", "NAME", "PROTO", "ONLINE")]
    for d in devs:
        online = {True: "yes", False: "no", None: "?"}.get(d.get("online"), "?")
        rows.append((str(d["did"]), d.get("model") or "", d.get("name") or "", d.get("protocol") or "", online))
    return format_table(rows)


def _fmt_latency(data: dict[str, Any]) -> str:
    rows = [("TRANSPORT", "CONNECTED", "RTT_MS", "ERRORS", "LAST_ERROR")]
    for name, t in sorted(data.get("transports", {}).items()):
        rtt = t.get("rtt_ms_ewma", t.get("p50_ms"))
        rows.append((name, str(t.get("connected", "?")), "-" if rtt is None else f"{rtt:.1f}",
                     str(t.get("errors", 0)), t.get("last_error", "") or ""))
    return format_table(rows)


async def run_client(args: argparse.Namespace) -> int:
    if args.cmd == "devices":
        data = await _call(args, "GET", "/api/devices")
        _print(args, data, _fmt_devices(data["devices"]))
    elif args.cmd == "get":
        data = await _call(args, "GET", "/api/props", params=[("key", f"{args.did}:{args.siid}:{args.piid}")])
        p = data["props"][0]
        _print(args, data, str(p["value"]) if p["code"] == 0 else None)
        return EXIT_OK if p["code"] == 0 else EXIT_API
    elif args.cmd == "set":
        body = {"props": [{"did": args.did, "siid": args.siid, "piid": args.piid,
                           "value": parse_value(args.value)}]}
        data = await _call(args, "POST", "/api/props", body=body)
        code = data["props"][0]["code"]
        if code == 0:
            msg = "ok"
        elif code == 1:
            msg = "accepted (MIoT code 1)"
        else:
            msg = f"failed (MIoT code {code})"
        _print(args, data, msg)
        return EXIT_OK if is_write_ok(code) else EXIT_API
    elif args.cmd == "action":
        body = {"did": args.did, "siid": args.siid, "aiid": args.aiid,
                "params": [parse_value(x) for x in args.params]}
        _print(args, await _call(args, "POST", "/api/action", body=body))
    elif args.cmd == "latency":
        data = await _call(args, "GET", "/api/latency")
        _print(args, data, _fmt_latency(data))
    return EXIT_OK


# ---- root-plan (offline) ---------------------------------------------------

GENERIC_PLAN = (
    "Confirm you own this gateway and that rooting it is acceptable for your warranty and network.",
    "Read-only identification: note model and firmware version from the vendor app or your own router's client list.",
    "Obtain the device token yourself (user action, never stored by UniHome).",
    "Back up the gateway configuration through the vendor app.",
    "Enable shell access using the gateway_root tool. This is a separate command that defaults to dry-run "
    "and needs --i-understand. UniHome never does it on startup.",
    "Install the in-gateway MQTT bridge and point it at your broker.",
    "Add a 'gateway_root' entry under \"transports\" in the UniHome JSON config with the gateway address.",
    "Verify with `unihome devices` and `unihome latency`.",
)


def build_root_plan(host: str, model: str) -> list[str]:
    """Prefer the gateway_root lane's own plan when installed; otherwise the generic one."""
    try:
        fn = importlib.import_module("unihome.transports.gateway_root").build_root_plan
        lines = [str(x) for x in fn(host, model)]
        if lines:
            return lines
    except Exception:  # missing module, missing function or lane bug: fall back, stay offline
        pass
    return list(GENERIC_PLAN)


def cmd_root_plan(args: argparse.Namespace) -> int:
    print(f"DRY-RUN root plan for {args.host}" + (f" ({args.model})" if args.model else ""))
    print("No connection is made and nothing is changed by this command.\n")
    for i, line in enumerate(build_root_plan(args.host, args.model), 1):
        print(f"{i}. {line}")
    return EXIT_OK


# ---- run -------------------------------------------------------------------

def cmd_run(args: argparse.Namespace) -> int:
    from unihome.daemon.app import Daemon
    from unihome.daemon.demo import demo_stack_factory

    cfg = load_config(args.config or default_path())
    if args.log_level:
        cfg.log_level = args.log_level.upper()
    logging.basicConfig(level=getattr(logging, cfg.log_level, logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not is_loopback(cfg.http.host) and not cfg.http.token:
        logging.getLogger("unihome").warning(
            "HTTP API listens on %s without a token; set http.token or UNIHOME_HTTP_TOKEN", cfg.http.host)
    daemon = Daemon(cfg, stack_factory=demo_stack_factory) if args.demo else Daemon(cfg)
    try:
        asyncio.run(daemon.run_forever())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        from unihome.daemon.integration import StackUnavailable
        if isinstance(exc, StackUnavailable):
            raise CliError(f"cannot start: {exc}", EXIT_USAGE) from None
        raise
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "run":
            return cmd_run(args)
        if args.cmd == "root-plan":
            return cmd_root_plan(args)
        if args.cmd == "migrate":
            return migrate_cmd.run_migrate(args)
        return asyncio.run(run_client(args))
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
