"""Panel WebSocket commands for rooted gateways and the central hub (SSH and host)."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .._util import update_entry_options
from ..const import DOMAIN, ROOT_CONFIRM_WORD, fast_copy
from ..core.redact import scrub
from .common import (
    _answer,
    _fail,
    _is_valid_port,
    _need_rt as _need_rt,
    _resolve_masked_secret,
    _save_gateway_entry,
    make_ws_cmd,
)


@make_ws_cmd("unihome/root_detect", {
    vol.Required("host"): str,
    vol.Optional("model"): str,
}, pass_rt=True)
async def ws_root_detect(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    await _answer(
        connection,
        msg,
        lambda: rt.wizard.detect(msg.get("host"), msg.get("model"), probe_mqtt=True),
    )


@make_ws_cmd("unihome/root_attach", {
    vol.Required("host"): str,
    vol.Optional("model"): str,
}, pass_rt=True)
async def ws_root_attach(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Directly register an already-rooted gateway whose MQTT port 1883 is open."""
    async def _work() -> dict[str, Any]:
        row = await rt.wizard.attach_existing(msg.get("host"), msg.get("model"))
        _save_gateway_entry(hass, rt, str(row["host"]), row)
        return {"ok": True, "gateway": row}

    await _answer(connection, msg, _work)


@make_ws_cmd("unihome/root_plan", {
    vol.Required("host"): str,
    vol.Optional("profile"): object,
}, pass_rt=True)
async def ws_root_plan(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    await _answer(
        connection,
        msg,
        lambda: rt.wizard.plan(msg.get("host"), msg.get("profile")),
    )


@make_ws_cmd("unihome/root_execute", {
    vol.Required("plan"): dict,
    vol.Required("confirm"): str,
}, pass_rt=True)
async def ws_root_execute(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Run a rooting plan. The confirm word is checked here, and the plan is rebuilt server side
    from its host/model: commands in the client's ``plan`` are never used."""
    if msg.get("confirm") != ROOT_CONFIRM_WORD:
        connection.send_error(msg["id"], "confirm_required",
                              f"type {ROOT_CONFIRM_WORD} to run the plan on the gateway")
        return
    plan = msg.get("plan")
    if not isinstance(plan, dict):
        connection.send_error(msg["id"], "invalid_format", "plan is required")
        return
    from ..core.wizard import gateway_entry

    host = plan.get("host")
    try:
        res = await rt.wizard.execute(host, plan, msg["confirm"])
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], res)
    if res.get("ok"):
        saved_host = str(res.get("host") or host)
        _save_gateway_entry(hass, rt, saved_host, gateway_entry(saved_host, res.get("plan") or {}))


@make_ws_cmd("unihome/gateway_control", {
    vol.Required("action"): vol.In((
        "pair", "pair_stop", "force_pair", "parent_scan", "remove", "reboot",
        "set_auto_recover_mqtt", "recover_mqtt",
    )),
    vol.Optional("gateway"): str,
    vol.Optional("device"): str,
    vol.Optional("seconds"): int,
    vol.Optional("dry_run", default=True): bool,
    vol.Optional("confirm"): str,
    vol.Optional("root_word"): str,
    vol.Optional("enabled"): bool,
}, pass_rt=True)
async def ws_gateway_control(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Preview (dry_run=True default) or run a rooted-gateway Zigbee/MQTT command from the Hubs page."""
    from unihome.transports.gateway_root.control import ControlError

    from ..services import _gateway_transport, _shell_factory

    action = msg["action"]
    if action == "set_auto_recover_mqtt":
        host = str(msg.get("gateway") or "").strip()
        if not host:
            connection.send_error(msg["id"], "invalid_format", "gateway host is required")
            return
        enabled_val = msg.get("enabled")
        if not isinstance(enabled_val, bool):
            connection.send_error(msg["id"], "invalid_format", "enabled boolean is required")
            return
        raw_gws = [dict(g) for g in (rt.option("gateways") or []) if isinstance(g, Mapping)]
        found = False
        for g in raw_gws:
            if str(g.get("host") or "").strip() == host:
                g["auto_recover_mqtt"] = enabled_val
                found = True
        if not found:
            connection.send_error(msg["id"], "not_found", f"rooted gateway not found: {scrub(host)[:64]}")
            return
        try:
            update_entry_options(hass, rt.entry, gateways=raw_gws)
        except Exception as e:
            _fail(connection, msg, e)
            return
        recovery: dict[str, Any] = {
            "enabled": enabled_val,
            "status": "idle",
            "reason": "",
            "hint": "",
            "attempts": 0,
            "max_attempts": 3,
        }
        try:
            t = _gateway_transport(rt, host)
        except Exception:
            t = None
        if t is not None:
            setter = getattr(t, "set_auto_recover_mqtt", None)
            if callable(setter):
                setter(enabled_val)
            snap_fn = getattr(t, "recovery_snapshot", None)
            if callable(snap_fn):
                recovery = snap_fn()
        connection.send_result(msg["id"], {
            "ok": True,
            "host": host,
            "auto_recover_mqtt": enabled_val,
            "recovery": recovery,
        })
        return
    if action == "recover_mqtt":
        try:
            t = _gateway_transport(rt, msg.get("gateway"))
            inj_shell = (hass.data.get(DOMAIN) or {}).get("gateway_shell")
            shell = inj_shell(t.config.host) if callable(inj_shell) else None
            res = await t.recover_mqtt(force=True, runner=shell)
        except Exception as e:
            _fail(connection, msg, e)
            return
        snap_fn = getattr(t, "recovery_snapshot", None)
        recovery = snap_fn() if callable(snap_fn) else {"status": getattr(res, "status", "idle")}
        connection.send_result(msg["id"], {
            "ok": bool(getattr(res, "ok", False)),
            "host": t.config.host,
            "connected": bool(getattr(getattr(t, "bridge", None), "connected", False)),
            "recovery": recovery,
        })
        return
    raw_seconds = msg.get("seconds")
    if raw_seconds is None:
        seconds = 60
    elif isinstance(raw_seconds, bool) or not isinstance(raw_seconds, int) or raw_seconds <= 0 or raw_seconds > 254:
        connection.send_error(msg["id"], "invalid_format", "seconds must be an integer between 1 and 254")
        return
    else:
        seconds = raw_seconds
    try:
        t = _gateway_transport(rt, msg.get("gateway"))
        dry_run = msg.get("dry_run", True) is not False
        shell = _shell_factory(hass)(t.config.host) if action == "reboot" and not dry_run else None
        res = await t.control(
            action,
            did=msg.get("device"),
            seconds=seconds,
            dry_run=dry_run,
            confirm=msg.get("confirm"),
            root_word=msg.get("root_word"),
            shell=shell,
        )
    except ControlError as e:
        connection.send_error(msg["id"], "invalid_command", scrub(str(e))[:200])
        return
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], res)


def _strict_port(raw: Any, default: int, *, allow_zero: bool = False) -> int:
    val = default if raw is None else raw
    if not _is_valid_port(val, allow_zero=allow_zero):
        raise ValueError("invalid port")
    return val


@make_ws_cmd("unihome/central_ssh_probe", {
    vol.Required("host"): str,
    vol.Optional("port", default=22): int,
    vol.Optional("lan_port", default=18889): int,
    vol.Optional("user", default="root"): str,
    vol.Optional("key_path", default=""): str,
    vol.Optional("password", default=""): str,
}, pass_rt=True)
async def ws_central_ssh_probe(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Read-only SSH probe of a Xiaomi hardware central hub router."""
    from unihome.transports.central_mips.ssh_bridge import CentralSshConfig, probe_central_ssh

    from ..core.stack_adapter import central_ssh_known_hosts

    stored = rt.option("central_ssh") or {}
    host = str(msg.get("host") or "").strip()
    stored_pwd = stored.get("password") if host and host == str(stored.get("host") or "") else ""
    pwd = _resolve_masked_secret(msg.get("password"), stored_pwd, keep=bool(stored_pwd))
    raw_lan = (
        msg["lan_port"]
        if "lan_port" in msg and msg["lan_port"] is not None
        else stored.get("lan_port", 18889)
    )
    try:
        port = _strict_port(msg.get("port"), 22)
        lan_port = _strict_port(raw_lan, 18889)
        cfg_dir = getattr(getattr(hass, "config", None), "config_dir", None)
        cfg = CentralSshConfig(
            enabled=True,
            host=host,
            port=port,
            lan_port=lan_port,
            user=str(msg.get("user") or "root"),
            key_path=str(msg.get("key_path") or ""),
            password=pwd,
            known_hosts=central_ssh_known_hosts(cfg_dir),
        ).validated()
    except ValueError as e:
        connection.send_error(msg["id"], "invalid_settings", scrub(str(e))[:200])
        return
    async def _probe() -> dict[str, Any]:
        return (await probe_central_ssh(cfg)).to_dict()

    await _answer(connection, msg, _probe)


@make_ws_cmd("unihome/central_ssh_save", {
    vol.Optional("enabled", default=True): bool,
    vol.Required("host"): str,
    vol.Optional("port", default=22): int,
    vol.Optional("user", default="root"): str,
    vol.Optional("key_path", default=""): str,
    vol.Optional("password"): str,
    vol.Optional("keep_password", default=False): bool,
    vol.Optional("mode", default="ssh_tunnel"): vol.In(("ssh_tunnel", "lan_direct")),
    vol.Optional("remote_port", default=0): int,
    vol.Optional("lan_port", default=18889): int,
    vol.Optional("plaintext", default=True): bool,
}, pass_rt=True)
def ws_central_ssh_save(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Validate and save hardware central hub SSH fast-link settings (never echoes password)."""
    from unihome.transports.central_mips.ssh_bridge import CentralSshConfig

    stored = rt.option("central_ssh") or {}
    pwd = _resolve_masked_secret(
        msg.get("password"),
        stored.get("password"),
        keep=bool(msg.get("keep_password")),
    )
    try:
        port = _strict_port(msg.get("port"), 22)
        remote_port = _strict_port(msg.get("remote_port"), 0, allow_zero=True)
        lan_port = _strict_port(msg.get("lan_port"), 18889)
        cfg = CentralSshConfig(
            enabled=bool(msg.get("enabled", True)),
            host=str(msg.get("host") or "").strip(),
            port=port,
            user=str(msg.get("user") or "root"),
            key_path=str(msg.get("key_path") or "").strip(),
            password=pwd,
            mode=str(msg.get("mode") or "ssh_tunnel"),
            remote_port=remote_port,
            lan_port=lan_port,
            plaintext=bool(msg.get("plaintext", True)),
        ).validated()
    except ValueError as e:
        connection.send_error(msg["id"], "invalid_settings", scrub(str(e))[:200])
        return
    saved = {
        "enabled": cfg.enabled,
        "host": cfg.host,
        "port": cfg.port,
        "user": cfg.user,
        "key_path": cfg.key_path,
        "password": cfg.password,
        "mode": cfg.mode,
        "remote_port": cfg.remote_port,
        "lan_port": cfg.lan_port,
        "plaintext": cfg.plaintext,
    }
    update_entry_options(hass, rt.entry, central_ssh=saved)
    connection.send_result(
        msg["id"], {"central_ssh": rt.central_ssh_payload({"central_ssh": saved})}
    )


@make_ws_cmd("unihome/central_ssh_clear", pass_rt=True)
def ws_central_ssh_clear(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Disable and remove saved hardware central hub SSH fast-link credentials."""
    from ..const import DEFAULT_OPTIONS

    blank = fast_copy(DEFAULT_OPTIONS["central_ssh"])
    update_entry_options(hass, rt.entry, central_ssh=blank)
    connection.send_result(
        msg["id"], {"ok": True, "central_ssh": rt.central_ssh_payload({"central_ssh": blank})}
    )


async def _tcp_port_open(
    host: str, port: int, timeout: float = 0.8, hass: HomeAssistant | None = None
) -> bool:
    """Return True when a TCP handshake succeeds within ``timeout`` seconds."""
    if hass is not None:
        probe_fn = (hass.data.get(DOMAIN) or {}).get("probe")
        if callable(probe_fn):
            try:
                return bool(await probe_fn(host, port, timeout))
            except Exception:
                return False
    from unihome.net.engine import tcp_probe as _engine_tcp_probe

    return (await _engine_tcp_probe(host, port, timeout=timeout)) is not None


@make_ws_cmd("unihome/central_host_save", {
    vol.Required("host"): str,
    vol.Optional("port", default=18883): int,
    vol.Optional("name"): str,
}, pass_rt=True)
async def ws_central_host_save(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Save a manual non-SSH Xiaomi central hub host/port (auto-probing 8883/18883)."""
    from ..core.settings import host_ok

    host = str(msg.get("host") or "").strip()
    port = msg.get("port", 18883)
    if not _is_valid_port(port):
        connection.send_error(msg["id"], "invalid_settings", "port must be 1..65535")
        return
    if not host or not host_ok(host):
        connection.send_error(msg["id"], "invalid_settings", "invalid central hub host")
        return
    if not await _tcp_port_open(host, port, 0.8, hass) and port in (8883, 18883):
        alt = 8883 if port == 18883 else 18883
        if await _tcp_port_open(host, alt, 0.8, hass):
            port = alt
    name = str(msg.get("name") or host).strip()[:80]
    hosts = [
        dict(h)
        for h in (rt.option("central_hosts") or [])
        if isinstance(h, dict) and h.get("host") != host
    ]
    hosts.append({"host": host, "port": port, "name": name, "manual": True})
    try:
        update_entry_options(hass, rt.entry, central_hosts=hosts)
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], {"ok": True, "central_hosts": hosts, "probed_port": port})


@make_ws_cmd("unihome/central_host_clear", {
    vol.Optional("host"): str,
    vol.Optional("retrust", default=False): bool,
}, pass_rt=True)
def ws_central_host_clear(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Remove saved central hub host entries and optionally clear stored TLS pins for re-trust."""
    target = str(msg.get("host") or "").strip()
    if target:
        hosts = [
            dict(h)
            for h in (rt.option("central_hosts") or [])
            if isinstance(h, dict) and h.get("host") != target
        ]
    else:
        hosts = []
    cur_opts = dict(rt.entry.options)
    updates: dict[str, Any] = {}
    if ("central_hosts" in cur_opts or hosts) and cur_opts.get("central_hosts") != hosts:
        updates["central_hosts"] = hosts
    retrust_cleared = False
    if msg.get("retrust"):
        pins = dict(rt.option("central_pins") or {})
        cleared_keys: set[str] = set()
        if target:
            for k, v in list(pins.items()):
                ks = str(k)
                v_host = str(v.get("host") or "").strip() if isinstance(v, Mapping) else ""
                v_key = str(v.get("hub_key") or "").strip() if isinstance(v, Mapping) else ""
                if (
                    ks == target
                    or ks.startswith((f"{target}:", f"[{target}]:"))
                    or ks == f"[{target}]"
                    or v_host == target
                    or v_key == target
                ):
                    pins.pop(k, None)
                    cleared_keys.add(ks)
                    if v_key:
                        cleared_keys.add(v_key)
                    retrust_cleared = True
        else:
            retrust_cleared = bool(pins)
            pins = {}
        if ("central_pins" in cur_opts or pins) and cur_opts.get("central_pins") != pins:
            updates["central_pins"] = pins
        if isinstance(getattr(rt, "applied_options", None), dict):
            rt.applied_options["central_pins"] = dict(pins)
        for _name, t in getattr(rt, "_router_transports", lambda: ())():
            cp = getattr(t, "cert_provider", None) or getattr(t, "_cert_provider", None)
            if cp is not None and callable(getattr(cp, "retrust", None)):
                with contextlib.suppress(Exception):
                    if target:
                        for ck in cleared_keys or {target}:
                            cp.retrust(ck)
                    else:
                        cp.retrust(None)
    if updates:
        update_entry_options(hass, rt.entry, **updates)
    connection.send_result(
        msg["id"], {"ok": True, "central_hosts": hosts, "retrust_cleared": retrust_cleared}
    )
