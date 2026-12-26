"""Migrator for ``home-assistant-matter-hub`` (HAMH) and UDP :5540 port conflict pre-check.

Scans host LaunchAgents, environment variables, common native host directories, or a manual path
for HAMH v5 KV stores and JSON bridge configs, translating filter rules into UniHome SmartCore
filters while protecting against silent UDP :5540 double-binding conflicts.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
import errno
import fnmatch
import getpass
import os
from pathlib import Path
import plistlib
import re
import socket
import subprocess
from typing import Any

from ._common import lower_set as _lower_set, lower_tuple as _lower_tuple, read_json_file
from .hap_storage import resolve_config_dir

_FLAG_STORAGE_RE = re.compile(r"""--storage-location(?:=|\s+)(?:"([^"]+)"|'([^']+)'|([^\s\\]+))""")
_FLAG_HTTP_PORT_RE = re.compile(r"""--http-port(?:=|\s+)(\d{2,5})""")
_FLAG_IFACE_RE = re.compile(r"""--mdns-network-interface(?:=|\s+)(?:"([^"]+)"|'([^']+)'|([^\s\\]+))""")
_ENV_KV_RE = re.compile(r"""^\s*([A-Z0-9_]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s#]+))""", re.M)


def _expand_shell_vars(raw: str, vars_map: Mapping[str, str]) -> str:
    out = raw
    for k, v in vars_map.items():
        out = out.replace(f"${{{k}}}", v).replace(f"${k}", v)
    return out


def _read_text_safe(path: Path, max_bytes: int = 65_536) -> str:
    try:
        if not path.is_file() or path.stat().st_size > max_bytes:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def _parse_hamh_launch_agent(plist_path: Path) -> dict[str, Any] | None:
    try:
        raw = plist_path.read_bytes()
        doc = plistlib.loads(raw)
    except Exception:
        return None
    if not isinstance(doc, Mapping):
        return None
    label = str(doc.get("Label") or "").strip()
    args = [str(x) for x in (doc.get("ProgramArguments") or ()) if x is not None]
    workdir = str(doc.get("WorkingDirectory") or "").strip()
    raw_env = doc.get("EnvironmentVariables")
    env_vars = (
        {str(k): str(v) for k, v in raw_env.items()}
        if isinstance(raw_env, Mapping)
        else {}
    )

    joined = " ".join(args)
    if args and Path(args[0]).is_file() and args[0].endswith(".sh"):
        sh_path = Path(args[0])
        sh_text = _read_text_safe(sh_path)
        if sh_text:
            base_dir = workdir or str(sh_path.parent)
            sh_vars = {"HERE": str(sh_path.parent), "PWD": base_dir, "HOME": str(Path.home())}
            for m in _ENV_KV_RE.finditer(sh_text):
                k = m.group(1)
                v = m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else m.group(4) or "")
                if "$(" in v or "`" in v:
                    continue
                sh_vars[k] = _expand_shell_vars(v, sh_vars)
            joined = f"{joined}\n{_expand_shell_vars(sh_text, sh_vars)}"

    storage_loc = env_vars.get("HAMH_STORAGE_LOCATION") or ""
    m_st = _FLAG_STORAGE_RE.search(joined)
    if m_st:
        storage_loc = next((g for g in m_st.groups() if g), storage_loc)
    elif workdir and (Path(workdir) / "data").is_dir():
        storage_loc = str(Path(workdir) / "data")

    http_port = 8482
    m_hp = _FLAG_HTTP_PORT_RE.search(joined)
    if m_hp:
        with suppress(ValueError):
            http_port = int(m_hp.group(1))

    iface = ""
    m_if = _FLAG_IFACE_RE.search(joined)
    if m_if:
        cand = next((g for g in m_if.groups() if g), "")
        if cand and "$" not in cand:
            iface = cand

    strip_global_v6 = "--mdns-strip-global-ipv6" in joined
    return {
        "plist_path": str(plist_path),
        "label": label,
        "workdir": workdir,
        "storage_path": str(Path(storage_loc).expanduser()) if storage_loc else "",
        "http_port": http_port,
        "mdns_interface": iface,
        "strip_global_ipv6": strip_global_v6,
    }


def _convert_hamh_filter(raw_filter: Any) -> dict[str, Any]:
    """Translate HAMH ``filter`` (``include`` / ``exclude`` matchers) into SmartCore filter."""
    flt = raw_filter if isinstance(raw_filter, Mapping) else {}
    include_items = flt.get("include") if isinstance(flt.get("include"), list) else []
    exclude_items = flt.get("exclude") if isinstance(flt.get("exclude"), list) else []

    inc_domains: list[str] = []
    inc_areas: list[str] = []
    inc_labels: list[str] = []
    inc_entities: list[str] = []
    inc_patterns: list[str] = []
    inc_platforms: list[str] = []

    exc_domains: list[str] = []
    exc_areas: list[str] = []
    exc_labels: list[str] = []
    exc_entities: list[str] = []
    exc_patterns: list[str] = []
    exc_platforms: list[str] = []

    def _bucket(items: list[Any], doms: list[str], areas: list[str], lbls: list[str], eids: list[str], pats: list[str], plats: list[str]) -> None:
        for item in items:
            if isinstance(item, str):
                val = item.strip()
                if val:
                    pats.append(val)
                continue
            if not isinstance(item, Mapping):
                continue
            ftype = str(item.get("type") or "").strip().lower()
            fval = str(item.get("value") or "").strip()
            if not fval:
                continue
            if ftype == "domain":
                doms.append(fval.lower())
            elif ftype == "area":
                areas.append(fval.lower())
            elif ftype == "label":
                lbls.append(fval.lower())
            elif ftype == "platform":
                plats.append(fval.lower())
            elif ftype in ("entity", "entity_id"):
                eids.append(fval.lower())
            else:
                pats.append(fval.lower())

    _bucket(include_items, inc_domains, inc_areas, inc_labels, inc_entities, inc_patterns, inc_platforms)
    _bucket(exclude_items, exc_domains, exc_areas, exc_labels, exc_entities, exc_patterns, exc_platforms)

    include_mode = str(flt.get("includeMode") or flt.get("include_mode") or "any").strip().lower()
    mode = "include" if (inc_domains or inc_areas or inc_labels or inc_entities or inc_patterns or inc_platforms) else (
        "exclude" if (exc_domains or exc_areas or exc_labels or exc_entities or exc_patterns or exc_platforms) else "all"
    )
    return {
        "mode": mode,
        "include_mode": "all" if include_mode == "all" else "any",
        "domains": sorted(set(inc_domains)),
        "areas": sorted(set(inc_areas)),
        "labels": sorted(set(inc_labels)),
        "platforms": sorted(set(inc_platforms)),
        "include_entities": sorted(set(inc_entities)),
        "include_patterns": sorted(set(inc_patterns)),
        "exclude_domains": sorted(set(exc_domains)),
        "exclude_areas": sorted(set(exc_areas)),
        "exclude_labels": sorted(set(exc_labels)),
        "exclude_platforms": sorted(set(exc_platforms)),
        "exclude_entities": sorted(set(exc_entities)),
        "exclude_patterns": sorted(set(exc_patterns)),
        "raw_hamh_filter": dict(flt),
    }



_NATIVE_HAMH_FILTER_CLS: Any = False


def _get_hamh_rust_filter_cls() -> Any:
    global _NATIVE_HAMH_FILTER_CLS
    if _NATIVE_HAMH_FILTER_CLS is False:
        try:
            from ..native import get_native_core

            _NATIVE_HAMH_FILTER_CLS = getattr(get_native_core(), "CompiledEntityFilter", None)
        except Exception:
            _NATIVE_HAMH_FILTER_CLS = None
        if not callable(_NATIVE_HAMH_FILTER_CLS):
            _NATIVE_HAMH_FILTER_CLS = None
    return _NATIVE_HAMH_FILTER_CLS


def compile_hamh_filter(flt: Mapping[str, Any]) -> Callable[[Mapping[str, Any]], bool]:
    """Compile a converted HAMH filter into a native Rust `CompiledEntityFilter` (or frozenset fallback)."""
    exc_doms = _lower_set(flt.get("exclude_domains"))
    exc_areas = _lower_set(flt.get("exclude_areas"))
    exc_lbls = _lower_set(flt.get("exclude_labels"))
    exc_plats = _lower_set(flt.get("exclude_platforms"))
    exc_eids = _lower_set(flt.get("exclude_entities"))
    exc_pats = _lower_tuple(flt.get("exclude_patterns"))

    inc_doms = _lower_set(flt.get("domains"))
    inc_areas = _lower_set(flt.get("areas"))
    inc_lbls = _lower_set(flt.get("labels"))
    inc_plats = _lower_set(flt.get("platforms"))
    inc_eids = _lower_set(flt.get("include_entities"))
    inc_pats = _lower_tuple(flt.get("include_patterns"))

    has_pri_inc = bool(inc_doms or inc_eids or inc_pats)
    has_sec_inc = bool(inc_areas or inc_lbls or inc_plats)
    has_inc = has_pri_inc or has_sec_inc
    mode = str(flt.get("mode") or ("include" if has_inc else "all")).strip().lower()
    raw_flt = flt.get("raw_hamh_filter")
    raw_inc_mode = raw_flt.get("includeMode") if isinstance(raw_flt, Mapping) else None
    include_all = (
        str(flt.get("include_mode") or flt.get("includeMode") or raw_inc_mode or "any")
        .strip()
        .lower()
        == "all"
    )

    if (
        not include_all
        and not (has_pri_inc and has_sec_inc)
        and not (not has_inc and mode == "include")
        and not inc_areas
        and not exc_areas
    ):
        flt_cls = _get_hamh_rust_filter_cls()
        if flt_cls is not None:
            with suppress(Exception):
                compiled = flt_cls({
                    "include_domains": list(inc_doms),
                    "include_entities": list(inc_eids),
                    "include_entity_globs": list(inc_pats),
                    "include_labels": list(inc_lbls),
                    "include_platforms": list(inc_plats),
                    "exclude_domains": list(exc_doms),
                    "exclude_entities": list(exc_eids),
                    "exclude_entity_globs": list(exc_pats),
                    "exclude_labels": list(exc_lbls),
                    "exclude_platforms": list(exc_plats),
                })
                return compiled.matches_snap

    def _match(snapshot: Mapping[str, Any]) -> bool:
        eid = str(snapshot.get("entity_id") or "").strip().lower()
        if not eid:
            return False
        dom = str(snapshot.get("domain") or eid.partition(".")[0]).strip().lower()
        snap_areas = {
            str(snapshot.get(k) or "").strip().lower()
            for k in ("area_id", "area_name", "room")
            if str(snapshot.get(k) or "").strip()
        }
        platform = str(snapshot.get("platform") or "").strip().lower()
        labels = {str(x).strip().lower() for x in (snapshot.get("labels") or ()) if str(x).strip()}

        if (
            dom in exc_doms
            or bool(snap_areas & exc_areas)
            or bool(labels & exc_lbls)
            or (bool(platform) and platform in exc_plats)
            or eid in exc_eids
            or any(fnmatch.fnmatchcase(eid, pat) for pat in exc_pats)
        ):
            return False

        if not has_inc:
            return mode != "include"

        if include_all:
            if inc_doms and dom not in inc_doms:
                return False
            if inc_areas and not (snap_areas & inc_areas):
                return False
            if inc_lbls and not (labels & inc_lbls):
                return False
            if inc_plats and platform not in inc_plats:
                return False
            if inc_eids and eid not in inc_eids:
                return False
            if inc_pats and not any(fnmatch.fnmatchcase(eid, pat) for pat in inc_pats):
                return False
            return True

        return (
            dom in inc_doms
            or bool(snap_areas & inc_areas)
            or bool(labels & inc_lbls)
            or (bool(platform) and platform in inc_plats)
            or eid in inc_eids
            or any(fnmatch.fnmatchcase(eid, pat) for pat in inc_pats)
        )

    return _match


def matches_hamh_filter(snapshot: Mapping[str, Any], flt: Mapping[str, Any]) -> bool:
    """Evaluate a converted HAMH filter (glob patterns, domains, areas, labels, platforms)."""
    return compile_hamh_filter(flt)(snapshot)


def _parse_hamh_storage_dir(
    storage_dir: Path,
    launchd_meta: Mapping[str, Any] | None = None,
    *,
    include_secrets: bool = False,
) -> dict[str, Any] | None:
    if not storage_dir.is_dir():
        return None

    app_dir = storage_dir / "app"
    bridges: list[dict[str, Any]] = []
    identities = read_json_file(app_dir / "entity-identities.data", dict_only=False)
    ident_map = (
        identities.get("identities")
        if isinstance(identities, Mapping) and isinstance(identities.get("identities"), Mapping)
        else {}
    )
    pid_raw = _read_text_safe(app_dir / "matter.pid", max_bytes=256).strip()
    pid_int: int | None = None
    if pid_raw:
        first_tok = pid_raw.split()[0]
        if first_tok.isascii() and first_tok.isdigit():
            pid_int = int(first_tok)

    def _normalize_bridge_doc(doc: Mapping[str, Any], source_file: Path) -> dict[str, Any] | None:
        bid = str(doc.get("id") or "").strip()
        if not bid and "name" not in doc:
            return None
        bid = bid or source_file.stem
        comm = doc.get("commissioning") if isinstance(doc.get("commissioning"), Mapping) else {}
        basic = doc.get("basicInformation") if isinstance(doc.get("basicInformation"), Mapping) else {}
        flt = _convert_hamh_filter(doc.get("filter"))
        ff = doc.get("featureFlags") if isinstance(doc.get("featureFlags"), Mapping) else {}
        bridge_idents = ident_map.get(bid) if isinstance(ident_map.get(bid), Mapping) else {}
        anchors = [
            str(v.get("lastEntityId") or v.get("anchorEntityId") or "")
            for v in bridge_idents.values()
            if isinstance(v, Mapping) and (v.get("lastEntityId") or v.get("anchorEntityId"))
        ]
        raw_port = doc.get("port")
        if raw_port in (None, "") or isinstance(raw_port, bool):
            port_i = 5540
        else:
            try:
                p_cand = int(raw_port)
                port_i = p_cand if 1 <= p_cand <= 65535 else 5540
            except (TypeError, ValueError, OverflowError):
                port_i = 5540
        raw_dev_count = doc.get("deviceCount")
        if raw_dev_count in (None, "") or isinstance(raw_dev_count, bool):
            dev_count = len(anchors)
        else:
            try:
                dev_count = max(0, int(raw_dev_count))
            except (TypeError, ValueError, OverflowError):
                dev_count = len(anchors)
        rec: dict[str, Any] = {
            "id": bid,
            "name": str(doc.get("name") or f"Matter Hub {bid[:8]}"),
            "port": port_i,
            "status": str(doc.get("status") or "unknown"),
            "device_count": dev_count,
            "filter": flt,
            "feature_flags": dict(ff),
            "basic_information": dict(basic),
            "discriminator": comm.get("discriminator"),
            "has_passcode": comm.get("passcode") is not None,
            "is_commissioned": bool(comm.get("isCommissioned", False)),
            "fabric_count": len(comm.get("fabrics") or []) if isinstance(comm.get("fabrics"), list) else 0,
            "anchored_entities": sorted(set(a for a in anchors if a)),
            "source_file": str(source_file),
        }
        if include_secrets:
            rec["passcode"] = comm.get("passcode")
            rec["manual_pairing_code"] = str(comm.get("manualPairingCode") or "")
            rec["qr_pairing_code"] = str(comm.get("qrPairingCode") or "")
        return rec

    # Layout A: @riddix/hamh v5 KV storage under app/bridges.ids & app/bridges.<id>
    ids_doc = read_json_file(app_dir / "bridges.ids", dict_only=False)
    seen_files: set[Path] = set()
    if isinstance(ids_doc, list):
        app_resolved = app_dir.resolve()
        for raw_id in ids_doc:
            bid = str(raw_id or "").strip()
            if not bid or "/" in bid or "\\" in bid or ".." in bid:
                continue
            bf = (app_dir / f"bridges.{bid}").resolve()
            if bf.parent != app_resolved:
                continue
            seen_files.add(bf)
            doc = read_json_file(bf, dict_only=False)
            if isinstance(doc, Mapping):
                norm = _normalize_bridge_doc(doc, bf)
                if norm:
                    bridges.append(norm)

    if app_dir.is_dir():
        for bf in sorted(app_dir.glob("bridges.*")):
            if bf in seen_files or bf.name in ("bridges.ids", "bridges.version"):
                continue
            doc = read_json_file(bf, dict_only=False)
            if isinstance(doc, Mapping):
                norm = _normalize_bridge_doc(doc, bf)
                if norm and all(b["id"] != norm["id"] for b in bridges):
                    bridges.append(norm)

    # Layout B: Flat JSON bridge configs directly inside storage_dir/*.json
    if not bridges:
        for jf in sorted(storage_dir.glob("*.json")):
            doc = read_json_file(jf, dict_only=False)
            if isinstance(doc, Mapping) and ("filter" in doc or "bridges" in doc):
                if isinstance(doc.get("bridges"), list):
                    for item in doc["bridges"]:
                        if isinstance(item, Mapping):
                            norm = _normalize_bridge_doc(item, jf)
                            if norm:
                                bridges.append(norm)
                else:
                    norm = _normalize_bridge_doc(doc, jf)
                    if norm:
                        bridges.append(norm)

    if not bridges and not (app_dir / "driver.json").is_file() and not pid_int:
        return None

    meta = dict(launchd_meta or {})
    raw_hp = meta.get("http_port")
    hp_i = 8482
    if raw_hp not in (None, "") and not isinstance(raw_hp, bool):
        try:
            cand_hp = int(raw_hp)
            if 1 <= cand_hp <= 65535:
                hp_i = cand_hp
        except (TypeError, ValueError, OverflowError):
            pass
    return {
        "storage_path": str(storage_dir),
        "pid": pid_int,
        "http_port": hp_i,
        "launchd_label": str(meta.get("label") or ""),
        "plist_path": str(meta.get("plist_path") or ""),
        "mdns_interface": str(meta.get("mdns_interface") or ""),
        "strip_global_ipv6": bool(meta.get("strip_global_ipv6", False)),
        "bridges": bridges,
    }


def scan_hamh_installations(
    config_dir: str | Path | None = None,
    *,
    extra_paths: Iterable[str | Path] = (),
    launch_agents_dir: str | Path | None = None,
    include_home_defaults: bool = True,
    include_secrets: bool = False,
) -> list[dict[str, Any]]:
    """Scan LaunchAgents, env vars, standard paths, and manual paths for HAMH configs."""
    cfg_dir = resolve_config_dir(config_dir=config_dir)
    agents_dir = (
        Path(launch_agents_dir).expanduser()
        if launch_agents_dir is not None
        else Path.home() / "Library" / "LaunchAgents"
    )

    candidate_meta: dict[Path, dict[str, Any]] = {}
    if agents_dir.is_dir():
        for plist in sorted(agents_dir.glob("*matter*.plist")):
            parsed = _parse_hamh_launch_agent(plist)
            if parsed and parsed.get("storage_path"):
                p = Path(parsed["storage_path"]).expanduser().resolve()
                candidate_meta[p] = parsed

    ordered_candidates: list[Path] = list(candidate_meta)
    for env_key in ("HAMH_STORAGE_LOCATION", "MATTER_HUB_STORAGE"):
        val = str(os.environ.get(env_key) or "").strip()
        if val:
            ordered_candidates.append(Path(val).expanduser().resolve())
    for raw in extra_paths:
        s = str(raw or "").strip()
        if s:
            ordered_candidates.append(Path(s).expanduser().resolve())
    if include_home_defaults:
        ordered_candidates.extend([
            (Path.home() / ".home-assistant-matter-hub").resolve(),
            (cfg_dir.parent / "matter-hub" / "data").resolve(),
            (Path.home() / "Services" / "homeassistant" / "matter-hub" / "data").resolve(),
        ])

    seen: set[Path] = set()
    installs: list[dict[str, Any]] = []
    for cand in ordered_candidates:
        if cand in seen:
            continue
        seen.add(cand)
        parsed_dir = _parse_hamh_storage_dir(
            cand, candidate_meta.get(cand), include_secrets=include_secrets
        )
        if parsed_dir is not None:
            installs.append(parsed_dir)
    return installs


def _probe_udp_busy(family: int, bind_host: str, port: int) -> bool:
    sock: socket.socket | None = None
    try:
        sock = socket.socket(family, socket.SOCK_DGRAM)
        if family == socket.AF_INET6 and hasattr(socket, "IPV6_V6ONLY"):
            with suppress(OSError):
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((bind_host, int(port)))
        return False
    except OSError as err:
        return err.errno in (errno.EADDRINUSE, errno.EACCES)
    finally:
        if sock is not None:
            with suppress(OSError):
                sock.close()


def _probe_tcp_listening(port: int) -> bool:
    if port <= 0:
        return False
    for host in ("127.0.0.1", "::1"):
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.settimeout(0.25)
            if sock.connect_ex((host, int(port))) == 0:
                return True
        except OSError:
            pass
        finally:
            if sock is not None:
                with suppress(OSError):
                    sock.close()
    return False


def _probe_pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _probe_pid_command(pid: int) -> str:
    with suppress(Exception):
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm="],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        return out.stdout.strip()
    return ""


def check_matter_port_conflict(
    port: int = 5540,
    http_port: int = 8482,
    *,
    installations: Iterable[Mapping[str, Any]] | None = None,
    probe_sockets: bool = True,
    ignore_pid: int | None = None,
) -> dict[str, Any]:
    """Detect whether UDP ``port`` (5540) or legacy HAMH HTTP ``http_port`` (8482) is active."""
    inst_list = list(installations) if installations is not None else []
    detected_http = int(http_port)
    launchd_label = ""
    pid_hint: int | None = None
    for inst in inst_list:
        if not launchd_label and inst.get("launchd_label"):
            launchd_label = str(inst["launchd_label"])
        raw_pid = inst.get("pid")
        if pid_hint is None and isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and _probe_pid_alive(raw_pid):
            pid_hint = raw_pid
        raw_ihp = inst.get("http_port")
        if raw_ihp and not isinstance(raw_ihp, bool):
            try:
                cand_ihp = int(raw_ihp)
                if 1 <= cand_ihp <= 65535:
                    detected_http = cand_ihp
            except (TypeError, ValueError, OverflowError):
                pass

    ipv4_busy = _probe_udp_busy(socket.AF_INET, "0.0.0.0", port) if probe_sockets else False
    ipv6_busy = _probe_udp_busy(socket.AF_INET6, "::", port) if probe_sockets else False
    http_alive = _probe_tcp_listening(detected_http) if probe_sockets else False

    pid: int | None = None
    process_name = ""
    if probe_sockets and (ipv4_busy or ipv6_busy):
        with suppress(Exception):
            out = subprocess.run(
                ["lsof", "-nP", f"-iUDP:{int(port)}"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            for line in out.stdout.splitlines()[1:]:
                cols = line.split()
                if len(cols) >= 2 and cols[1].isascii() and cols[1].isdigit():
                    process_name = cols[0]
                    pid = int(cols[1])
                    break

    if pid is None and pid_hint is not None:
        hint_cmd = _probe_pid_command(pid_hint)
        if hint_cmd:
            if any(tok in hint_cmd.lower() for tok in ("matter", "node", "hamh")):
                pid = pid_hint
                process_name = Path(hint_cmd).name or hint_cmd
        elif not probe_sockets:
            pid = pid_hint
            process_name = "home-assistant-matter-hub"

    uid_str = str(os.getuid()) if hasattr(os, "getuid") else "$(id -u)"
    user_name = getpass.getuser() or "user"
    stop_cmd = ""
    if launchd_label:
        stop_cmd = f"launchctl bootout gui/{uid_str}/{launchd_label}"
    elif pid:
        stop_cmd = f"kill {pid}"

    conflict = bool(ipv4_busy or ipv6_busy)
    owned_by_smartcore = bool(
        conflict and ignore_pid is not None and pid is not None and pid == ignore_pid
    )
    if owned_by_smartcore:
        conflict = False
        ipv4_busy = False
        ipv6_busy = False
        process_name = "unihome-smartcore-matter"
        stop_cmd = ""
        msg = f"SmartCore Matter Bridge is actively listening on UDP :{port}."
    elif conflict or http_alive:
        holder = f"{process_name or 'process'} (PID {pid})" if pid else (process_name or "another Matter Hub process")
        if conflict:
            msg = (
                f"Matter UDP :{port} is currently held by {holder}"
                + (f" and HTTP :{detected_http} is active" if http_alive else "")
                + (f". Stop it first with: {stop_cmd}" if stop_cmd else ".")
            )
        else:
            msg = (
                f"Legacy Matter Hub HTTP :{detected_http} ({holder}) is alive; stop it before sharing Matter endpoints."
            )
    else:
        msg = f"UDP :{port} is free and ready for SmartCore Matter."

    return {
        "conflict": conflict,
        "owned_by_smartcore": owned_by_smartcore,
        "port": int(port),
        "ipv4_busy": ipv4_busy,
        "ipv6_busy": ipv6_busy,
        "http_port": detected_http,
        "http_port_alive": http_alive,
        "pid": pid,
        "process_name": process_name,
        "launchd_label": launchd_label,
        "user": user_name,
        "stop_command": stop_cmd,
        "message": msg,
    }


__all__ = [
    "check_matter_port_conflict",
    "compile_hamh_filter",
    "matches_hamh_filter",
    "scan_hamh_installations",
]
