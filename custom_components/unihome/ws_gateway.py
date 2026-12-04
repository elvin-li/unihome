"""Panel WebSocket commands for rooted gateways and the central hub (SSH and host)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from ._util import update_entry_options
from .const import DOMAIN, ROOT_CONFIRM_WORD
from .ws_common import _fail, _need_rt, _resolve_masked_secret, _save_gateway_entry


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_detect",
    vol.Required("host"): str,
    vol.Optional("model"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_detect(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        connection.send_result(
            msg["id"],
            await rt.wizard.detect(msg.get("host"), msg.get("model"), probe_mqtt=True),
        )
    except Exception as e:
        _fail(connection, msg, e)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_attach",
    vol.Required("host"): str,
    vol.Optional("model"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_attach(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Directly register an already-rooted gateway whose MQTT port 1883 is open."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        row = await rt.wizard.attach_existing(msg.get("host"), msg.get("model"))
    except Exception as e:
        _fail(connection, msg, e)
        return
    saved_host = str(row["host"])
    _save_gateway_entry(hass, rt, saved_host, row)
    connection.send_result(msg["id"], {"ok": True, "gateway": row})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_plan",
    vol.Required("host"): str,
    vol.Optional("profile"): object,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_plan(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        connection.send_result(msg["id"], await rt.wizard.plan(msg.get("host"), msg.get("profile")))
    except Exception as e:
        _fail(connection, msg, e)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_execute",
    vol.Required("plan"): dict,
    vol.Required("confirm"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_execute(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Run a rooting plan. The confirm word is checked here, and the plan is rebuilt server side
    from its host/model: commands in the client's ``plan`` are never used."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    if msg.get("confirm") != ROOT_CONFIRM_WORD:
        connection.send_error(msg["id"], "confirm_required",
                              f"type {ROOT_CONFIRM_WORD} to run the plan on the gateway")
        return
    plan = msg.get("plan")
    if not isinstance(plan, dict):
        connection.send_error(msg["id"], "invalid_format", "plan is required")
        return
    from .wizard import gateway_entry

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


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/gateway_control",
    vol.Required("action"): vol.In(("pair", "pair_stop", "force_pair", "parent_scan", "remove", "reboot")),
    vol.Optional("gateway"): str,
    vol.Optional("device"): str,
    vol.Optional("seconds"): int,
    vol.Optional("dry_run", default=True): bool,
    vol.Optional("confirm"): str,
    vol.Optional("root_word"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_gateway_control(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Preview (dry_run=True default) or run a rooted-gateway Zigbee command from the Hubs page."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.transports.gateway_root.control import ControlError

    from .services import _gateway_transport, _shell_factory

    action = msg["action"]
    raw_seconds = msg.get("seconds")
    if raw_seconds is None:
        seconds = 60
    elif isinstance(raw_seconds, bool) or not isinstance(raw_seconds, int) or raw_seconds <= 0:
        connection.send_error(msg["id"], "invalid_format", "seconds must be a positive integer")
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
        connection.send_error(msg["id"], "invalid_command", str(e))
        return
    except Exception as e:
        connection.send_error(msg["id"], "failed", str(e)[:200])
        return
    connection.send_result(msg["id"], res)


def _strict_port(raw: Any, default: int, *, allow_zero: bool = False) -> int:
    val = default if raw is None else raw
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError("invalid port")
    lo = 0 if allow_zero else 1
    if not lo <= val <= 65535:
        raise ValueError("port out of range")
    return val


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/central_ssh_probe",
    vol.Required("host"): str,
    vol.Optional("port", default=22): int,
    vol.Optional("lan_port", default=18889): int,
    vol.Optional("user", default="root"): str,
    vol.Optional("key_path", default=""): str,
    vol.Optional("password", default=""): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_central_ssh_probe(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Read-only SSH probe of a Xiaomi hardware central hub router."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.transports.central_mips.ssh_bridge import CentralSshConfig, probe_central_ssh

    from .redact import MASK
    from .stack_adapter import central_ssh_known_hosts

    stored = rt.option("central_ssh") or {}
    host = str(msg.get("host") or "").strip()
    pwd = str(msg.get("password") or "")
    if (not pwd or pwd == MASK) and host and host == str(stored.get("host") or ""):
        pwd = str(stored.get("password") or "")
    raw_lan = msg["lan_port"] if "lan_port" in msg and msg["lan_port"] is not None else stored.get("lan_port", 18889)
    try:
        port = _strict_port(msg.get("port"), 22)
        lan_port = _strict_port(raw_lan, 18889)
        cfg = CentralSshConfig(
            enabled=True,
            host=host,
            port=port,
            lan_port=lan_port,
            user=str(msg.get("user") or "root"),
            key_path=str(msg.get("key_path") or ""),
            password=pwd,
            known_hosts=central_ssh_known_hosts(getattr(getattr(hass, "config", None), "config_dir", None)),
        ).validated()
    except ValueError as e:
        connection.send_error(msg["id"], "invalid_settings", str(e))
        return
    try:
        res = await probe_central_ssh(cfg)
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], res.to_dict())


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/central_ssh_save",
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
})
@websocket_api.require_admin
@callback
def ws_central_ssh_save(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Validate and save hardware central hub SSH fast-link settings (never echoes password)."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.transports.central_mips.ssh_bridge import CentralSshConfig

    stored = rt.option("central_ssh") or {}
    pwd = _resolve_masked_secret(msg.get("password"), stored.get("password"), keep=bool(msg.get("keep_password")))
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
        connection.send_error(msg["id"], "invalid_settings", str(e))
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
    connection.send_result(msg["id"], {"central_ssh": rt.central_ssh_payload({"central_ssh": saved})})


@websocket_api.websocket_command({vol.Required("type"): "unihome/central_ssh_clear"})
@websocket_api.require_admin
@callback
def ws_central_ssh_clear(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Disable and remove saved hardware central hub SSH fast-link credentials."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    import copy

    from .const import DEFAULT_OPTIONS

    blank = copy.deepcopy(DEFAULT_OPTIONS["central_ssh"])
    update_entry_options(hass, rt.entry, central_ssh=blank)
    connection.send_result(msg["id"], {"ok": True, "central_ssh": rt.central_ssh_payload({"central_ssh": blank})})


async def _tcp_port_open(host: str, port: int, timeout: float = 0.8, hass: HomeAssistant | None = None) -> bool:
    """Return True when a TCP handshake succeeds within ``timeout`` seconds."""
    if hass is not None:
        probe_fn = (hass.data.get(DOMAIN) or {}).get("probe")
        if callable(probe_fn):
            try:
                return bool(await probe_fn(host, port, timeout))
            except Exception:
                return False
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    except (OSError, TimeoutError):
        return False
    try:
        writer.close()
        await writer.wait_closed()
    except OSError:
        pass
    return True


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/central_host_save",
    vol.Required("host"): str,
    vol.Optional("port", default=18883): int,
    vol.Optional("name"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_central_host_save(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Save a manual non-SSH Xiaomi central hub host/port (auto-probing 8883/18883)."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    import ipaddress
    from .settings import _HOSTNAME

    host = str(msg.get("host") or "").strip()
    port = msg.get("port", 18883)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        connection.send_error(msg["id"], "invalid_settings", "port must be 1..65535")
        return
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not host or not _HOSTNAME.match(host):
            connection.send_error(msg["id"], "invalid_settings", "invalid central hub host")
            return
    if not await _tcp_port_open(host, port, 0.8, hass) and port in (8883, 18883):
        alt = 8883 if port == 18883 else 18883
        if await _tcp_port_open(host, alt, 0.8, hass):
            port = alt
    name = str(msg.get("name") or host).strip()[:80]
    hosts = [dict(h) for h in (rt.option("central_hosts") or []) if isinstance(h, dict) and h.get("host") != host]
    hosts.append({"host": host, "port": port, "name": name, "manual": True})
    before_tasks = set(getattr(hass, "_tasks", ()))
    try:
        update_entry_options(hass, rt.entry, central_hosts=hosts)
        new_tasks = [t for t in getattr(hass, "_tasks", ()) if t not in before_tasks]
        if new_tasks:
            await asyncio.gather(*new_tasks, return_exceptions=True)
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], {"ok": True, "central_hosts": hosts, "probed_port": port})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/central_host_clear",
    vol.Optional("host"): str,
    vol.Optional("retrust", default=False): bool,
})
@websocket_api.require_admin
@callback
def ws_central_host_clear(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Remove saved central hub host entries and optionally clear stored TLS pins for re-trust."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    target = str(msg.get("host") or "").strip()
    if target:
        hosts = [dict(h) for h in (rt.option("central_hosts") or []) if isinstance(h, dict) and h.get("host") != target]
    else:
        hosts = []
    next_opts: dict[str, Any] = {**rt.entry.options, "central_hosts": hosts}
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
                    or ks.startswith(f"{target}:")
                    or ks == f"[{target}]"
                    or ks.startswith(f"[{target}]:")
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
        next_opts["central_pins"] = pins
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
    hass.config_entries.async_update_entry(rt.entry, options=next_opts)
    connection.send_result(msg["id"], {"ok": True, "central_hosts": hosts, "retrust_cleared": retrust_cleared})
