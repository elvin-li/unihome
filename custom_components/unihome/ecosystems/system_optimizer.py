"""Lazy-loaded System Optimizer & HAOS/Container memory/registry diagnostics.

This module is imported on demand only when the user opens the System Optimizer
tab, invokes its WebSocket commands, or calls ``unihome.optimize_memory``.
It has zero startup import cost.
"""
from __future__ import annotations



import contextlib
import ctypes
from datetime import UTC, datetime
import json
import math
import os
import re
import resource
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterable, Mapping, MutableMapping
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .._util import (
    ha_config_dir,
    iter_device_entries,
    iter_entity_entries,
    maybe_await,
    run_blocking,
)
from unihome.net import jsonwire

from ..const import DEFAULT_OPTIONS, DOMAIN
_ENTITY_ID_TOKEN_RE = re.compile(r"(?<![a-z0-9_])([a-z][a-z0-9_]*\.[a-z0-9_]+)(?![a-z0-9_])")
_HEAVY_STACK_MODULES: tuple[str, ...] = (
    "habluetooth",
    "dbus_fast",
    "aioesphomeapi",
    "bleak",
    "PIL",
    "numpy",
    "mcp",
    "paho",
    "pyatv",
    "micro_vad_cpp",
    "serialx",
)
_REDUNDANT_WITH_UNIHOME: frozenset[str] = frozenset({
    "bluetooth",
    "upnp",
    "home_connect",
    "aqara_gateway",
    "xiaomi_home",
    "xiaomi_miot",
    "xiaomi_miio",
    "xiaomi_ble",
    "xiaomi_gateway3",
    "matter",
    "homekit",
    "homekit_controller",
})
_IDLE_CANDIDATES: frozenset[str] = frozenset({
    "marketplace",
    "hacs",
    "mcp_server",
    "plex",
    "mqtt",
    "edge_tts",
    "hasslife",
    "shopping_list",
    "radio_browser",
    "google_translate",
    "thread",
})
_PROTECTED_DOMAINS: frozenset[str] = frozenset({
    "apple_tv",
    "music_assistant",
    "cast",
    "assist_pipeline",
    "ollama",
    "mobile_app",
    "google_assistant",
    "met",
    "recorder",
    DOMAIN,
})
_DEFAULT_CONFIG_SUBCOMPONENTS: tuple[str, ...] = (
    "assist_pipeline",
    "automation",
    "backup",
    "config",
    "counter",
    "energy",
    "frontend",
    "hardware",
    "history",
    "homeassistant_alerts",
    "http",
    "input_boolean",
    "input_button",
    "input_datetime",
    "input_number",
    "input_select",
    "input_text",
    "logbook",
    "mobile_app",
    "my",
    "network",
    "person",
    "recorder",
    "scene",
    "schedule",
    "script",
    "sun",
    "system_health",
    "timer",
    "zone",
)
_MAX_SCAN_FILE_BYTES = 4 * 1024 * 1024
_SUBPROCESS_TIMEOUT_S = 2.0
_STUB_DOMAINS: frozenset[str] = frozenset({"esphome", "homekit_controller"})
_STUB_MARKER = ".unihome_stub"
_SAFE_DOMAIN_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_STUB_LABELS: dict[str, str] = {
    "esphome": "ESPHome",
    "homekit_controller": "HomeKit Device",
}
_SAFE_IDLE_AUTO_EXCLUDE: frozenset[str] = frozenset({"mcp_server", "hacs", "marketplace"})
_XIAOMI_MIGRATE_DOMAINS: tuple[str, ...] = (
    "xiaomi_home",
    "xiaomi_miot",
    "xiaomi_miio",
    "xiaomi_ble",
    "aqara_gateway",
    "xiaomi_gateway3",
)
_VOICE_DOMAINS: frozenset[str] = frozenset({
    "assist_pipeline",
    "conversation",
    "ollama",
    "macos_hear",
    "macos_say",
})
def _detect_runtime_kind() -> str:
    """Detect whether HA runs under HAOS, a generic container, or native OS."""
    if os.environ.get("SUPERVISOR_TOKEN") or os.path.exists("/run/supervisor"):
        return "haos"
    if os.path.exists("/etc/os-release"):
        with contextlib.suppress(OSError):
            txt = Path("/etc/os-release").read_text(encoding="utf-8", errors="ignore").lower()
            if "home assistant os" in txt or "hassos" in txt:
                return "haos"
    if os.path.exists("/.dockerenv"):
        return "container"
    if os.path.exists("/proc/1/cgroup"):
        with contextlib.suppress(OSError):
            cg = Path("/proc/1/cgroup").read_text(encoding="utf-8", errors="ignore").lower()
            if any(tok in cg for tok in ("docker", "containerd", "kubepods", "lxc", "podman")):
                return "container"
    return "native"
def _detect_c_allocator() -> str:
    """Inspect the active process C allocator without mutating allocator state."""
    proc = None
    with contextlib.suppress(Exception):
        proc = ctypes.CDLL(None)
    if proc is not None:
        if getattr(proc, "mallctl", None) is not None:
            return "jemalloc"
        if getattr(proc, "malloc_trim", None) is not None:
            return "glibc"
    if sys.platform.startswith("linux"):
        with contextlib.suppress(Exception):
            libc = ctypes.CDLL("libc.so.6")
            if getattr(libc, "malloc_trim", None) is not None:
                return "glibc"
        if os.path.exists("/etc/alpine-release") or any(Path("/lib").glob("ld-musl-*")):
            return "musl"
        return "unknown"
    if sys.platform == "darwin":
        return "darwin"
    return "unknown"
def _parse_kb_line(line: str) -> float | None:
    parts = line.split()
    if len(parts) < 2:
        return None
    try:
        return float(parts[1])
    except ValueError:
        return None
def read_process_memory_info() -> dict[str, Any]:
    """Read process RSS, swap, threads, allocator info, and heavy loaded modules."""
    runtime_kind = _detect_runtime_kind()
    python_alloc = os.environ.get("PYTHONMALLOC") or "pymalloc"
    c_allocator = _detect_c_allocator()
    heavy_modules = [mod for mod in _HEAVY_STACK_MODULES if mod in sys.modules]

    rss_mb: float | None = None
    rss_anon_mb: float | None = None
    swap_mb: float | None = None
    threads: int | None = None
    mem_total_mb: float | None = None
    mem_available_mb: float | None = None

    if sys.platform.startswith("linux"):
        with contextlib.suppress(OSError):
            status = Path("/proc/self/status").read_text(encoding="utf-8", errors="ignore")
            for line in status.splitlines():
                if line.startswith("VmRSS:"):
                    kb = _parse_kb_line(line)
                    if kb is not None:
                        rss_mb = round(kb / 1024.0, 1)
                elif line.startswith("RssAnon:"):
                    kb = _parse_kb_line(line)
                    if kb is not None:
                        rss_anon_mb = round(kb / 1024.0, 1)
                elif line.startswith("VmSwap:"):
                    kb = _parse_kb_line(line)
                    if kb is not None:
                        swap_mb = round(kb / 1024.0, 1)
                elif line.startswith("Threads:"):
                    val = _parse_kb_line(line)
                    if val is not None:
                        threads = int(val)
        with contextlib.suppress(OSError):
            meminfo = Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore")
            for line in meminfo.splitlines():
                if line.startswith("MemTotal:"):
                    kb = _parse_kb_line(line)
                    if kb is not None:
                        mem_total_mb = round(kb / 1024.0, 1)
                elif line.startswith("MemAvailable:"):
                    kb = _parse_kb_line(line)
                    if kb is not None:
                        mem_available_mb = round(kb / 1024.0, 1)
    elif sys.platform == "darwin":
        with contextlib.suppress(Exception):
            proc = subprocess.run(
                ["ps", "-o", "rss=", "-p", str(os.getpid())],
                capture_output=True,
                text=True,
                timeout=_SUBPROCESS_TIMEOUT_S,
                check=False,
            )
            if proc.returncode == 0:
                cols = proc.stdout.strip().split()
                if cols:
                    rss_mb = round(float(cols[0]) / 1024.0, 1)
        with contextlib.suppress(Exception):
            proc_m = subprocess.run(
                ["ps", "-M", "-p", str(os.getpid())],
                capture_output=True,
                text=True,
                timeout=_SUBPROCESS_TIMEOUT_S,
                check=False,
            )
            if proc_m.returncode == 0:
                lines = [ln for ln in proc_m.stdout.splitlines() if ln.strip()]
                if len(lines) > 1:
                    threads = len(lines) - 1
        if threads is None:
            threads = threading.active_count()

    if rss_mb is None:
        with contextlib.suppress(Exception):
            ru = resource.getrusage(resource.RUSAGE_SELF)
            divisor = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
            rss_mb = round(float(ru.ru_maxrss) / divisor, 1)

    return {
        "runtime_kind": runtime_kind,
        "platform": sys.platform,
        "pid": os.getpid(),
        "rss_mb": rss_mb,
        "rss_anon_mb": rss_anon_mb,
        "swap_mb": swap_mb,
        "threads": threads,
        "mem_total_mb": mem_total_mb,
        "mem_available_mb": mem_available_mb,
        "python_alloc": python_alloc,
        "c_allocator": c_allocator,
        "heavy_modules": heavy_modules,
    }
def _safe_read_text(path: Path, root_resolved: Path) -> str:
    try:
        if path.is_symlink():
            return ""
        resolved = path.resolve()
        if not resolved.is_relative_to(root_resolved):
            return ""
        st = resolved.stat()
        if not path.is_file() or st.st_size > _MAX_SCAN_FILE_BYTES:
            return ""
        return resolved.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
def _safe_file_mb(path: Path) -> float | None:
    try:
        if path.is_file():
            return round(path.stat().st_size / (1024.0 * 1024.0), 2)
    except OSError:
        pass
    return None
def _collect_disk_and_mem_telemetry(
    config_dir: Path | None,
    candidate_domains: tuple[str, ...],
    candidate_entity_ids: dict[str, tuple[str, ...]],
) -> dict[str, Any]:
    """Run blocking disk, YAML/Lovelace reference, and memory reads off the event loop."""
    mem = read_process_memory_info()
    out: dict[str, Any] = {
        "memory": mem,
        "entity_registry_mb": None,
        "recorder_db_mb": None,
        "hacsfiles_count": 0,
        "hacsfiles_urls": [],
        "assist_engines": [],
        "has_default_config": False,
        "has_recorder_config": False,
        "config_yaml_domains": [],
        "domain_refs": {},
        "entry_entity_refs": {},
    }
    if config_dir is None or not config_dir.is_dir():
        return out

    try:
        root_resolved = config_dir.resolve()
    except OSError:
        return out

    storage_dir = config_dir / ".storage"
    out["entity_registry_mb"] = _safe_file_mb(storage_dir / "core.entity_registry")

    db_path = config_dir / "home-assistant_v2.db"
    db_mb = _safe_file_mb(db_path)
    if db_mb is not None:
        wal_mb = _safe_file_mb(config_dir / "home-assistant_v2.db-wal") or 0.0
        out["recorder_db_mb"] = round(db_mb + wal_mb, 2)

    # Scan .storage/lovelace_resources for /hacsfiles/
    lr_text = _safe_read_text(storage_dir / "lovelace_resources", root_resolved)
    hacsfiles_urls: list[str] = []
    if lr_text:
        with contextlib.suppress(ValueError, TypeError):
            parsed = jsonwire.loads(lr_text)
            items = ((parsed.get("data") or {}).get("items") or []) if isinstance(parsed, dict) else []
            for item in items:
                if isinstance(item, Mapping):
                    url = str(item.get("url") or "")
                    if "/hacsfiles/" in url.lower():
                        hacsfiles_urls.append(url)
    out["hacsfiles_count"] = len(hacsfiles_urls)
    out["hacsfiles_urls"] = hacsfiles_urls[:10]

    # Scan .storage/assist_pipeline.pipelines for active engines
    assist_text = _safe_read_text(storage_dir / "assist_pipeline.pipelines", root_resolved)
    assist_engines: list[str] = []
    if assist_text:
        with contextlib.suppress(ValueError, TypeError):
            parsed = jsonwire.loads(assist_text)
            items = ((parsed.get("data") or {}).get("items") or []) if isinstance(parsed, dict) else []
            for item in items:
                if isinstance(item, Mapping):
                    for key in ("conversation_engine", "stt_engine", "tts_engine"):
                        val = str(item.get(key) or "").strip()
                        if val:
                            assist_engines.append(val)
    out["assist_engines"] = sorted(set(assist_engines))
    assist_joined = "\n".join(out["assist_engines"]).lower()

    # Read configuration.yaml + packages/*.yaml + automations/scripts/scenes + lovelace*
    yaml_files: list[Path] = []
    for name in ("configuration.yaml", "automations.yaml", "scripts.yaml", "scenes.yaml"):
        p = config_dir / name
        if p.is_file():
            yaml_files.append(p)
    pkg_dir = config_dir / "packages"
    if pkg_dir.is_dir() and not pkg_dir.is_symlink():
        with contextlib.suppress(OSError):
            for p in sorted(pkg_dir.rglob("*.yaml"))[:50]:
                yaml_files.append(p)
    if storage_dir.is_dir() and not storage_dir.is_symlink():
        with contextlib.suppress(OSError):
            for p in sorted(storage_dir.glob("lovelace*"))[:25]:
                yaml_files.append(p)

    texts: list[str] = []
    cfg_yaml_text = ""
    for p in yaml_files:
        txt = _safe_read_text(p, root_resolved)
        if txt:
            texts.append(txt)
            if p.name == "configuration.yaml":
                cfg_yaml_text = txt

    if cfg_yaml_text:
        out["has_default_config"] = bool(re.search(r"^\s*default_config\s*:", cfg_yaml_text, re.M))
        out["has_recorder_config"] = bool(re.search(r"^\s*recorder\s*:", cfg_yaml_text, re.M))
        top_keys = re.findall(r"^([a-z][a-z0-9_]*)\s*:", cfg_yaml_text, re.M)
        out["config_yaml_domains"] = sorted(set(top_keys))

    corpus = "\n".join(texts)
    corpus_low = corpus.lower()

    domain_refs: dict[str, int] = {}
    for dom in candidate_domains:
        dom_low = dom.lower()
        refs = 0
        if dom_low in assist_joined:
            refs += 1
        if corpus_low:
            rx = re.compile(
                rf"(?:^|\W)(?:{re.escape(dom_low)}\.|platform:\s*{re.escape(dom_low)}\b|^{re.escape(dom_low)}\s*:)",
                re.M,
            )
            refs += len(rx.findall(corpus_low))
        domain_refs[dom] = refs
    out["domain_refs"] = domain_refs

    entry_entity_refs: dict[str, int] = {}
    if corpus_low:
        referenced_eids = set(_ENTITY_ID_TOKEN_RE.findall(corpus_low))
        for eid_key, eids in candidate_entity_ids.items():
            cnt = 0
            for ent_id in eids:
                if not ent_id:
                    continue
                ent_low = ent_id.lower()
                if ent_low in referenced_eids or (
                    _ENTITY_ID_TOKEN_RE.fullmatch(ent_low) is None and ent_low in corpus_low
                ):
                    cnt += 1
            entry_entity_refs[eid_key] = cnt
    out["entry_entity_refs"] = entry_entity_refs
    return out
def _build_guides(
    *,
    mem: Mapping[str, Any],
    disk: Mapping[str, Any],
    active_domains: set[str],
    esphome_mdns_warning: bool,
) -> list[dict[str, Any]]:
    """Build copyable, environment-tailored optimization snippets."""
    runtime_kind = str(mem.get("runtime_kind") or "native")
    python_alloc = str(mem.get("python_alloc") or "pymalloc")
    c_alloc = str(mem.get("c_allocator") or "unknown")
    platform = str(mem.get("platform") or sys.platform)

    kept_defaults = [c for c in _DEFAULT_CONFIG_SUBCOMPONENTS if c in active_domains or c in (
        "automation", "config", "frontend", "history", "http", "logbook", "person",
        "recorder", "scene", "script", "sun", "system_health", "zone",
    )]
    yaml_domains = set(disk.get("config_yaml_domains") or ())
    if not (disk.get("assist_engines") or ()) and not (yaml_domains & {"assist_pipeline", "conversation"}):
        kept_defaults = [c for c in kept_defaults if c != "assist_pipeline"]
    slim_lines = ["homeassistant:", "  # Replaced default_config: to skip unused Bluetooth/UPnP/Cloud stacks"]
    for comp in kept_defaults:
        slim_lines.append(f"{comp}:")
    slim_yaml = "\n".join(slim_lines)

    recorder_yaml = (
        "recorder:\n"
        "  commit_interval: 30\n"
        "  purge_keep_days: 7\n"
        "  auto_purge: true\n"
        "  exclude:\n"
        "    domains:\n"
        "      - camera\n"
        "      - media_player\n"
        "    entity_globs:\n"
        "      - sensor.*_uptime\n"
        "      - sensor.*_signal_strength"
    )

    guides: list[dict[str, Any]] = [
        {
            "id": "slim_default_config",
            "title": "Slim configuration.yaml (Replace default_config)",
            "title_zh": "精简 configuration.yaml（替换 default_config）",
            "description": (
                "Replaces default_config: while keeping your active core integrations "
                "(avoids loading unused bluetooth/upnp/cloud stacks)."
            ),
            "description_zh": (
                "用显式核心模块替换 default_config:，保留当前已用集成并跳过未用的蓝牙/UPnP/云服务模块。"
            ),
            "applicable": runtime_kind in ("haos", "container") or bool(disk.get("has_default_config")),
            "snippet": slim_yaml,
        },
        {
            "id": "recorder_wear_guard",
            "title": "Recorder SD / eMMC Wear Guard",
            "title_zh": "Recorder 数据库与存储保护",
            "description": (
                "Reduces SQLite write amplification and keeps DB growth bounded."
                + (f" Current DB: {disk['recorder_db_mb']} MB." if disk.get("recorder_db_mb") is not None else "")
            ),
            "description_zh": (
                "延长提交间隔并排除高频状态实体，降低 SD/eMMC 写入损耗。"
                + (f" 当前数据库体积：{disk['recorder_db_mb']} MB。" if disk.get("recorder_db_mb") is not None else "")
            ),
            "applicable": True,
            "snippet": recorder_yaml,
        },
    ]

    if esphome_mdns_warning:
        guides.append({
            "id": "esphome_mdns_disable",
            "title": "Disable Built-in ESPHome mDNS Discovery",
            "title_zh": "停用内置 ESPHome mDNS 发现（释放 aioesphomeapi）",
            "description": (
                "Ignored ESPHome entries still load aioesphomeapi and dbus_fast when mDNS discovery is active. "
                "If UniHome manages all your ESPHome devices, install an empty custom_components/esphome override stub "
                "or disable mDNS inside each ESPHome device firmware YAML."
            ),
            "description_zh": (
                "即使已忽略 ESPHome 发现条目，内置 mDNS 仍会加载 aioesphomeapi 与 dbus_fast。"
                "若所有 ESPHome 设备已统一交由 UniHome 管理，建议放置空的 custom_components/esphome 覆盖桩，"
                "或在各 ESPHome 设备固件 YAML 中关闭 mDNS 广播。"
            ),
            "applicable": True,
            "snippet": "# Inside each ESPHome device firmware YAML (not HA configuration.yaml):\nmdns:\n  disabled: true",
        })

    if runtime_kind == "native" and python_alloc == "pymalloc":
        if platform == "darwin":
            native_snip = (
                "<!-- ~/Library/LaunchAgents/org.homeassistant.plist -->\n"
                "<key>EnvironmentVariables</key>\n"
                "<dict>\n"
                "  <key>PYTHONMALLOC</key>\n"
                "  <string>malloc</string>\n"
                "</dict>"
            )
        else:
            native_snip = (
                "# /etc/systemd/system/home-assistant.service.d/override.conf\n"
                "[Service]\n"
                "Environment=PYTHONMALLOC=malloc"
            )
        guides.append({
            "id": "native_pythonmalloc",
            "title": f"Native PYTHONMALLOC=malloc (currently {python_alloc} / {c_alloc})",
            "title_zh": f"原生部署建议 PYTHONMALLOC=malloc（当前 {python_alloc} / {c_alloc}）",
            "description": (
                "Routing Python small allocations directly to the OS allocator improves RSS return "
                "after cache trims on native macOS/Linux installs."
            ),
            "description_zh": (
                "将 Python 小块内存直通系统分配器，可在释放缓存后更快将空闲页归还操作系统。"
            ),
            "applicable": True,
            "snippet": native_snip,
        })

    if active_domains & _VOICE_DOMAINS:
        guides.append({
            "id": "voice_pipeline_slim",
            "title": "Slim Assist / Voice Pipeline (~27 MB)",
            "title_zh": "精简 Assist / 语音对话管线（可再省 ~27 MB）",
            "description": (
                "assist_pipeline / conversation / hassil preload micro_vad_cpp, speex_noise_cpp, "
                "and intent catalogs (numpy is pulled separately by camera/img_util via turbojpeg). "
                "On HA 2026.12+, bootstrap.DEFAULT_INTEGRATIONS (BASE_PLATFORMS) and helpers/service.py "
                "_base_components() eagerly load assist_satellite, conversation, and ai_task, so removing "
                "configuration.yaml entries alone will not unload the ~21+ MB voice stack."
            ),
            "description_zh": (
                "assist_pipeline / conversation / hassil 会常驻加载 VAD 与意图词库（若启用摄像头，numpy 另由 camera/img_util 经 turbojpeg 引入）。"
                "注意 HA 2026.12+ 的 bootstrap.DEFAULT_INTEGRATIONS (BASE_PLATFORMS) 与 helpers/service.py 的 "
                "_base_components() 会无条件预加载语音平台，仅从 configuration.yaml 移除条目无法真正卸载这 ~21+ MB 语音栈。"
            ),
            "applicable": True,
            "snippet": "# In configuration.yaml (replace default_config: and omit assist_pipeline:/conversation:)\n# HA 2026.12+: also exclude assist_satellite, conversation, ai_task, stt, tts, wake_word\n# from BASE_PLATFORMS in homeassistant/bootstrap.py and lazy-load helpers/service.py _base_components(), then restart HA.",
        })

    if "mcp_server" in active_domains or "mcp" in sys.modules:
        guides.append({
            "id": "mcp_sidecar",
            "title": "Offload mcp_server to Lightweight Sidecar (~26 MB)",
            "title_zh": "用轻量反代替代内置 mcp_server（可再省 ~26 MB）",
            "description": (
                "HA built-in mcp_server imports the full Python mcp SDK, pydantic, and jsonschema. "
                "Moving MCP behind a tiny sidecar proxy allows disabling mcp_server in HA."
            ),
            "description_zh": (
                "内置 mcp_server 会引入完整 mcp Python SDK、pydantic 与 jsonschema（约 26-29 MB）。"
                "建议用独立轻量 MCP sidecar 代理到 HA HTTP API 后停用内置 mcp_server。"
            ),
            "applicable": True,
            "snippet": "# Route /api/mcp and /mcp_server/* to your lightweight MCP sidecar in reverse proxy,\n# then disable the built-in mcp_server integration entry and restart HA.",
        })

    return guides
def _entry_list(hass: Any) -> list[Any]:
    cfg_entries = getattr(hass, "config_entries", None)
    if cfg_entries is None:
        return []
    fn = getattr(cfg_entries, "async_entries", None)
    if callable(fn):
        return list(fn())
    return []
def _is_managed_stub(cc_dir: Path, domain: str) -> bool:
    dom_dir = cc_dir / domain
    if not dom_dir.is_dir():
        return False
    if (dom_dir / _STUB_MARKER).is_file():
        return True
    mf_path = dom_dir / "manifest.json"
    if not mf_path.is_file():
        return False
    with contextlib.suppress(OSError, ValueError, TypeError):
        data = jsonwire.loads(mf_path.read_text(encoding="utf-8"))
        if isinstance(data, Mapping):
            name = str(data.get("name") or "")
            reqs = data.get("requirements")
            deps = data.get("dependencies")
            return "(Disabled Override)" in name and reqs == [] and deps == []
    return False
def _stub_manifest(domain: str) -> str:
    label = _STUB_LABELS.get(domain, domain)
    payload = {
        "domain": domain,
        "name": f"{label} (Disabled Override)",
        "codeowners": ["@elvin-li"],
        "config_flow": True,
        "dependencies": [],
        "iot_class": "local_push",
        "requirements": [],
        "version": "1.0.0",
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
def _stub_init_py(domain: str) -> str:
    return (
        f'"""Zero-dependency override stub for ``{domain}`` installed by UniHome System Optimizer."""\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n"
        "async def async_setup(hass: Any, config: dict[str, Any]) -> bool:\n"
        "    del hass, config\n"
        "    return True\n\n"
        "async def async_setup_entry(hass: Any, entry: Any) -> bool:\n"
        "    del hass, entry\n"
        "    return True\n\n"
        "async def async_unload_entry(hass: Any, entry: Any) -> bool:\n"
        "    del hass, entry\n"
        "    return True\n"
    )
def _stub_config_flow_py(domain: str) -> str:
    cls_name = "".join(part.capitalize() for part in domain.split("_")) + "DisabledConfigFlow"
    return (
        f'"""Config flow stub that aborts ``{domain}`` discovery so heavy deps stay unloaded."""\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n"
        "from homeassistant import config_entries\n\n"
        f"class {cls_name}(config_entries.ConfigFlow, domain={domain!r}):\n"
        "    VERSION = 1\n\n"
        "    async def _abort(self, _info: Any = None) -> Any:\n"
        '        return self.async_abort(reason="disabled_by_unihome")\n\n'
        "    async_step_user = _abort\n"
        "    async_step_zeroconf = _abort\n"
        "    async_step_dhcp = _abort\n"
        "    async_step_mqtt = _abort\n"
        "    async_step_hassio = _abort\n"
        "    async_step_homekit = _abort\n"
        "    async_step_reauth = _abort\n"
        "    async_step_reconfigure = _abort\n"
        "    async_step_discovery_confirm = _abort\n"
    )
def _install_override_stub(config_dir: Path | None, domain: str) -> str:
    if config_dir is None or domain not in _STUB_DOMAINS:
        return "invalid"
    cc_dir = config_dir / "custom_components"
    target = cc_dir / domain
    if target.exists():
        if not target.is_dir() or not _is_managed_stub(cc_dir, domain):
            return "conflict_custom"
    target.mkdir(parents=True, exist_ok=True)
    (target / "manifest.json").write_text(_stub_manifest(domain), encoding="utf-8")
    (target / "__init__.py").write_text(_stub_init_py(domain), encoding="utf-8")
    (target / "config_flow.py").write_text(_stub_config_flow_py(domain), encoding="utf-8")
    (target / _STUB_MARKER).write_text("unihome-managed-stub\n", encoding="utf-8")
    return "installed"
def _remove_override_stub(config_dir: Path | None, domain: str) -> str:
    if config_dir is None or domain not in _STUB_DOMAINS:
        return "skipped"
    cc_dir = config_dir / "custom_components"
    target = cc_dir / domain
    if not target.is_dir() or not _is_managed_stub(cc_dir, domain):
        return "skipped"
    shutil.rmtree(target)
    return "removed"
def _archive_custom_components_sync(
    config_dir: Path | None,
    domains: Iterable[str],
    protected_domains: set[str],
) -> list[dict[str, str]]:
    if config_dir is None or not config_dir.is_dir():
        return []
    cc_dir = config_dir / "custom_components"
    if not cc_dir.is_dir():
        return []
    try:
        cc_resolved = cc_dir.resolve()
    except OSError:
        return []
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    archive_root = config_dir / ".unihome_backups" / "archived_custom_components" / stamp
    results: list[dict[str, str]] = []
    for raw_dom in domains:
        dom = str(raw_dom or "").strip()
        if not _SAFE_DOMAIN_RE.fullmatch(dom) or dom == DOMAIN or dom in protected_domains:
            results.append({"domain": dom, "status": "refused"})
            continue
        src = cc_dir / dom
        if not src.is_dir() or src.is_symlink():
            results.append({"domain": dom, "status": "not_found"})
            continue
        try:
            src_resolved = src.resolve()
            src_resolved.relative_to(cc_resolved)
        except (OSError, ValueError):
            results.append({"domain": dom, "status": "refused"})
            continue
        archive_root.mkdir(parents=True, exist_ok=True)
        dst = archive_root / dom
        if dst.exists():
            dst = archive_root / f"{dom}_{int(os.getpid())}"
        shutil.move(str(src), str(dst))
        results.append({"domain": dom, "status": "archived", "archive_path": str(dst)})
    return results
def _dir_size_kb(path: Path) -> float:
    total = 0
    with contextlib.suppress(OSError):
        for p in path.rglob("*"):
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
    return round(total / 1024.0, 1)
def _scan_override_stubs_and_unused_cc(
    config_dir: Path | None,
    active_domains: set[str],
    yaml_domains: set[str],
    hacsfiles_count: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cc_dir = (config_dir / "custom_components") if config_dir is not None else None
    stubs: list[dict[str, Any]] = []
    for dom in sorted(_STUB_DOMAINS):
        exists = bool(cc_dir is not None and (cc_dir / dom).exists())
        managed = bool(cc_dir is not None and _is_managed_stub(cc_dir, dom))
        stubs.append({
            "domain": dom,
            "installed": exists and managed,
            "managed_by_unihome": managed,
            "conflict_custom": exists and not managed,
        })

    unused: list[dict[str, Any]] = []
    if cc_dir is not None and cc_dir.is_dir():
        with contextlib.suppress(OSError):
            for child in sorted(cc_dir.iterdir()):
                if not child.is_dir() or child.is_symlink():
                    continue
                dom = child.name
                if not _SAFE_DOMAIN_RE.fullmatch(dom) or dom == DOMAIN:
                    continue
                if _is_managed_stub(cc_dir, dom):
                    continue
                if dom in active_domains or dom in yaml_domains:
                    continue
                if dom in ("hacs", "marketplace") and hacsfiles_count > 0:
                    continue
                name = dom
                version = ""
                mf = child / "manifest.json"
                if mf.is_file():
                    with contextlib.suppress(OSError, ValueError, TypeError):
                        parsed = jsonwire.loads(mf.read_text(encoding="utf-8"))
                        if isinstance(parsed, Mapping):
                            name = str(parsed.get("name") or dom)
                            version = str(parsed.get("version") or "")
                unused.append({
                    "domain": dom,
                    "name": name,
                    "version": version,
                    "size_kb": _dir_size_kb(child),
                })
    return stubs, unused
def _read_rust_io_hub_stats(rt: Any) -> dict[str, Any]:
    bo_count = len(getattr(rt, "bridge_only", ()) or ()) if rt is not None else 0
    stats: dict[str, Any] = {
        "active": False,
        "esphome_conns": 0,
        "hci_taps": 0,
        "mqtt_conns": 0,
        "tcp_conns": 0,
        "udp_conns": 0,
        "ws_conns": 0,
        "ble_rx_total": 0,
        "ble_dropped_filter": 0,
        "ble_dropped_dedup": 0,
        "ble_emitted": 0,
        "state_dropped_dedup": 0,
        "pings_replied": 0,
        "bridge_only_count": bo_count,
    }
    mod = sys.modules.get("unihome.net.io_hub")
    hub = getattr(mod, "_singleton", None) if mod is not None else None
    if hub is None or getattr(hub, "_closed", True):
        return stats
    metrics_fn = getattr(hub, "metrics", None)
    if not callable(metrics_fn):
        return stats
    with contextlib.suppress(Exception):
        m = metrics_fn()
        if isinstance(m, Mapping):
            stats["active"] = True
            for key in (
                "esphome_conns",
                "hci_taps",
                "mqtt_conns",
                "tcp_conns",
                "udp_conns",
                "ws_conns",
                "ble_rx_total",
                "ble_dropped_filter",
                "ble_dropped_dedup",
                "ble_emitted",
                "state_dropped_dedup",
                "pings_replied",
            ):
                stats[key] = int(m.get(key, 0) or 0)
    return stats
def _find_entry(hass: Any, entry_id: str) -> Any | None:
    cfg_entries = getattr(hass, "config_entries", None)
    if cfg_entries is None:
        return None
    getter = getattr(cfg_entries, "async_get_entry", None)
    if callable(getter):
        found = getter(entry_id)
        if found is not None:
            return found
    for entry in _entry_list(hass):
        if str(getattr(entry, "entry_id", "") or "") == entry_id:
            return entry
    return None
def _is_entry_ignored(entry: Any) -> bool:
    src = str(getattr(entry, "source", "") or "").lower()
    if src == "ignore":
        return True
    state = getattr(entry, "state", None)
    state_val = str(getattr(state, "value", state or "")).lower()
    return state_val == "ignore"
def _is_orphaned_deleted_entity(item: Any, all_entry_ids: set[str]) -> bool:
    if getattr(item, "orphaned_timestamp", None) is not None:
        return True
    ceid = getattr(item, "config_entry_id", None)
    return bool(ceid) and str(ceid) not in all_entry_ids
def _is_orphaned_deleted_device(item: Any, all_entry_ids: set[str]) -> bool:
    if getattr(item, "orphaned_timestamp", None) is not None:
        return True
    if hasattr(item, "config_entry_id"):
        ceid = getattr(item, "config_entry_id", None)
        if ceid is not None:
            return str(ceid) != "" and str(ceid) not in all_entry_ids
        return False
    cids = {str(c) for c in (getattr(item, "config_entries", ()) or ()) if c}
    if not cids:
        return False
    return not bool(cids & all_entry_ids)
async def async_scan_ha_system(hass: Any, rt: Any) -> dict[str, Any]:
    """Scan Home Assistant memory, registries, integrations, and config bloat."""
    entries = _entry_list(hass)
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    all_entry_ids: set[str] = {
        str(getattr(e, "entry_id", "") or "")
        for e in entries
        if getattr(e, "entry_id", None)
    }

    entry_active_entities: dict[str, int] = {}
    entry_total_entities: dict[str, int] = {}
    entry_entity_ids: dict[str, list[str]] = {}
    for ent in iter_entity_entries(ent_reg):
        ceid = str(getattr(ent, "config_entry_id", "") or "")
        if not ceid:
            continue
        entry_total_entities[ceid] = entry_total_entities.get(ceid, 0) + 1
        if getattr(ent, "disabled_by", None) is None:
            entry_active_entities[ceid] = entry_active_entities.get(ceid, 0) + 1
        eid = str(getattr(ent, "entity_id", "") or "")
        if eid:
            entry_entity_ids.setdefault(ceid, []).append(eid)

    entry_devices: dict[str, int] = {}
    for dev in iter_device_entries(dev_reg):
        for ceid in getattr(dev, "config_entries", ()) or ():
            ceid_s = str(ceid or "")
            if ceid_s:
                entry_devices[ceid_s] = entry_devices.get(ceid_s, 0) + 1

    deleted_entities = getattr(ent_reg, "deleted_entities", None) or {}
    deleted_entities_total = len(deleted_entities)
    del_ent_iter: Iterable[Any] = (
        deleted_entities.values() if isinstance(deleted_entities, Mapping) else deleted_entities
    )
    deleted_entities_orphan = sum(
        1 for item in del_ent_iter if _is_orphaned_deleted_entity(item, all_entry_ids)
    )

    deleted_devices = getattr(dev_reg, "_deleted_devices", None)
    if deleted_devices is None:
        deleted_devices = getattr(dev_reg, "deleted_devices", None)
    if deleted_devices is None:
        deleted_devices = {}
    deleted_devices_total = len(deleted_devices)
    del_dev_iter: Iterable[Any] = (
        deleted_devices.values() if isinstance(deleted_devices, Mapping) else deleted_devices
    )
    deleted_devices_orphan = sum(
        1 for item in del_dev_iter if _is_orphaned_deleted_device(item, all_entry_ids)
    )

    candidate_domains = tuple(sorted({
        *(str(getattr(e, "domain", "") or "") for e in entries if getattr(e, "domain", None)),
        *_REDUNDANT_WITH_UNIHOME,
        *_IDLE_CANDIDATES,
    }))
    candidate_entity_ids: dict[str, tuple[str, ...]] = {
        eid: tuple(entry_entity_ids.get(eid, ()))
        for eid in all_entry_ids
    }

    config_dir = ha_config_dir(hass)
    disk = await run_blocking(
        hass,
        _collect_disk_and_mem_telemetry,
        config_dir,
        candidate_domains,
        candidate_entity_ids,
    )
    mem = disk["memory"]
    hacsfiles_count = int(disk.get("hacsfiles_count") or 0)
    domain_refs: dict[str, int] = disk.get("domain_refs") or {}
    entry_entity_refs: dict[str, int] = disk.get("entry_entity_refs") or {}
    assist_joined = "\n".join(disk.get("assist_engines") or ()).lower()

    redundant_entries: list[dict[str, Any]] = []
    idle_entries: list[dict[str, Any]] = []
    protected_entries: list[dict[str, Any]] = []
    disabled_entries: list[dict[str, Any]] = []
    ignored_esphome_count = 0
    active_esphome_count = 0
    ignored_hkc_count = 0
    active_hkc_count = 0
    active_domains: set[str] = set(disk.get("config_yaml_domains") or ())

    for entry in entries:
        entry_id = str(getattr(entry, "entry_id", "") or "")
        domain = str(getattr(entry, "domain", "") or "")
        title = str(getattr(entry, "title", "") or domain)
        disabled_by = getattr(entry, "disabled_by", None)
        ignored = _is_entry_ignored(entry)
        entity_count = entry_active_entities.get(entry_id, 0)
        total_entity_count = entry_total_entities.get(entry_id, 0)
        device_count = entry_devices.get(entry_id, 0)

        if domain == "esphome":
            if ignored or disabled_by is not None:
                ignored_esphome_count += 1
            else:
                active_esphome_count += 1
        elif domain == "homekit_controller":
            if ignored or disabled_by is not None:
                ignored_hkc_count += 1
            else:
                active_hkc_count += 1

        if ignored:
            continue

        if disabled_by is not None:
            dis_str = str(getattr(disabled_by, "value", disabled_by)).lower()
            if domain != DOMAIN and dis_str == "user":
                disabled_entries.append({
                    "entry_id": entry_id,
                    "domain": domain,
                    "title": title,
                    "disabled_by": dis_str,
                    "entity_count": total_entity_count,
                })
            continue

        active_domains.add(domain)
        refs = int(domain_refs.get(domain, 0)) + int(entry_entity_refs.get(entry_id, 0))
        in_assist = bool(domain and domain.lower() in assist_joined)
        has_refs = refs > 0 or in_assist

        if domain in _PROTECTED_DOMAINS:
            reason = (
                "UniHome core integration"
                if domain == DOMAIN
                else ("Used by active Assist pipeline" if in_assist else "Protected core / media / voice integration")
            )
            protected_entries.append({
                "entry_id": entry_id,
                "domain": domain,
                "title": title,
                "entity_count": entity_count,
                "has_refs": has_refs,
                "reason": reason,
            })
            continue

        if domain in _REDUNDANT_WITH_UNIHOME:
            safe = entity_count == 0 and not has_refs
            reason = (
                "Superseded by UniHome (0 active entities, 0 YAML/Lovelace refs)"
                if safe
                else "Has active entities or YAML/Lovelace refs — migrate or clean up first"
            )
            redundant_entries.append({
                "entry_id": entry_id,
                "domain": domain,
                "title": title,
                "entity_count": entity_count,
                "device_count": device_count,
                "has_refs": has_refs,
                "safe": safe,
                "reason": reason,
            })
            continue

        if domain in _IDLE_CANDIDATES:
            used_by_hacs = domain in ("hacs", "marketplace") and hacsfiles_count > 0
            if used_by_hacs or has_refs or entity_count > 0:
                if used_by_hacs:
                    reason = f"Referenced by {hacsfiles_count} Lovelace /hacsfiles/ resource(s)"
                elif in_assist:
                    reason = "Used in active Assist pipeline"
                elif has_refs:
                    reason = "Referenced in YAML / Lovelace config"
                else:
                    reason = f"Has {entity_count} active entity/entities"
                protected_entries.append({
                    "entry_id": entry_id,
                    "domain": domain,
                    "title": title,
                    "entity_count": entity_count,
                    "has_refs": has_refs or used_by_hacs,
                    "reason": reason,
                })
            else:
                idle_entries.append({
                    "entry_id": entry_id,
                    "domain": domain,
                    "title": title,
                    "entity_count": entity_count,
                    "has_refs": False,
                    "safe": True,
                    "reason": "0 active entities, 0 YAML/Lovelace/Assist refs",
                })
            continue

        if entity_count > 0 or has_refs:
            protected_entries.append({
                "entry_id": entry_id,
                "domain": domain,
                "title": title,
                "entity_count": entity_count,
                "has_refs": has_refs,
                "reason": f"{entity_count} active entity/entities" if entity_count > 0 else "Referenced in YAML/Lovelace",
            })

    yaml_domains = set(disk.get("config_yaml_domains") or ())
    override_stubs, unused_custom_components = await run_blocking(
        hass,
        _scan_override_stubs_and_unused_cc,
        config_dir,
        active_domains,
        yaml_domains,
        hacsfiles_count,
    )
    stub_by_domain = {s["domain"]: s for s in override_stubs}
    rust_io_hub = _read_rust_io_hub_stats(rt)

    takeover_plan: list[dict[str, Any]] = []
    xiaomi_active = [d for d in _XIAOMI_MIGRATE_DOMAINS if d in active_domains]
    if xiaomi_active:
        takeover_plan.append({
            "id": "migrate_xiaomi_ecosystems",
            "title": "Migrate Xiaomi / Aqara Integrations to UniHome",
            "title_zh": "迁移米家 / Aqara 旧版集成至 UniHome",
            "description": f"Detected active legacy integrations ({', '.join(xiaomi_active)}). Use Migration Assistant to hand over entity IDs safely.",
            "description_zh": f"检测到已启用的旧版集成（{', '.join(xiaomi_active)}），建议先使用切换助理无损保留 entity_id 移交至 UniHome。",
            "count": len(xiaomi_active),
            "domains": xiaomi_active,
            "safe": False,
            "action_kind": "navigate",
            "target_view": "migrate",
            "target_subtab": "migrate",
            "estimated_mb": 12.0,
        })

    if "switch_as_x" in active_domains:
        sw_count = sum(1 for e in entries if getattr(e, "domain", None) == "switch_as_x" and getattr(e, "disabled_by", None) is None and not _is_entry_ignored(e))
        takeover_plan.append({
            "id": "adopt_switch_as_x",
            "title": "Adopt switch_as_x Helpers into UniHome Lights",
            "title_zh": "一键接管 switch_as_x 灯光转换辅助实体",
            "description": f"Found {sw_count or 1} active switch_as_x helper(s) that UniHome can expose natively as light entities.",
            "description_zh": f"检测到 {sw_count or 1} 个 switch_as_x 辅助实体，可由 UniHome 直接以 light 实体接管并保留原 entity_id。",
            "count": sw_count or 1,
            "domains": ["switch_as_x"],
            "safe": True,
            "action_kind": "apply",
            "apply_payload": {"adopt_switch_as_x": True},
            "estimated_mb": 3.0,
        })

    if "upnp" in active_domains:
        takeover_plan.append({
            "id": "adopt_router_wan",
            "title": "Adopt UPnP Router WAN Entities into UniHome",
            "title_zh": "接管 UPnP 路由器外网状态与 IP 实体",
            "description": "Adopt existing UPnP WAN status / external IP sensors into UniHome so upnp / ssdp can be disabled.",
            "description_zh": "将现存 UPnP 路由器 WAN 状态与外网 IP 实体无缝移交给 UniHome，随后可停用 upnp / ssdp。",
            "count": 1,
            "domains": ["upnp"],
            "safe": True,
            "action_kind": "apply",
            "apply_payload": {"adopt_router_wan": True},
            "estimated_mb": 4.0,
        })

    if active_esphome_count > 0:
        takeover_plan.append({
            "id": "takeover_esphome_proxies",
            "title": "Hand Over ESPHome Nodes to UniHome Native Rust Kernel",
            "title_zh": "将 ESPHome 节点收口至 UniHome 原生 Rust 内核",
            "description": f"{active_esphome_count} active ESPHome entry/entries can run directly inside UniHome SmartCoreIoHub.",
            "description_zh": f"当前有 {active_esphome_count} 个启用中的 ESPHome 条目，可交由 UniHome 原生 Tokio 内核直连。",
            "count": active_esphome_count,
            "domains": ["esphome"],
            "safe": False,
            "action_kind": "navigate",
            "target_view": "ecosystems",
            "estimated_mb": 12.0,
        })

    esp_stub = stub_by_domain.get("esphome") or {}
    if (ignored_esphome_count > 0 or "aioesphomeapi" in sys.modules) and active_esphome_count == 0 and not esp_stub.get("installed") and not esp_stub.get("conflict_custom"):
        takeover_plan.append({
            "id": "install_esphome_stub",
            "title": "Install Zero-Dep ESPHome Override Stub (~11 MB)",
            "title_zh": "安装 ESPHome 空覆盖桩（卸载 aioesphomeapi / dbus_fast，省 ~11 MB）",
            "description": "Ignored ESPHome entries still import aioesphomeapi & dbus_fast via mDNS. Install the empty override stub and restart HA.",
            "description_zh": "已忽略的 ESPHome 条目仍会在 mDNS 发现时拖入 aioesphomeapi 与 dbus_fast，一键安装空覆盖桩后重启即可彻底卸载。",
            "count": max(1, ignored_esphome_count),
            "domains": ["esphome"],
            "safe": True,
            "action_kind": "apply",
            "apply_payload": {"install_stub_domains": ["esphome"]},
            "estimated_mb": 11.0,
        })

    hkc_stub = stub_by_domain.get("homekit_controller") or {}
    if (ignored_hkc_count > 0 or "aiohomekit" in sys.modules) and active_hkc_count == 0 and not hkc_stub.get("installed") and not hkc_stub.get("conflict_custom"):
        takeover_plan.append({
            "id": "install_homekit_controller_stub",
            "title": "Install Zero-Dep HomeKit Device Override Stub (~8 MB)",
            "title_zh": "安装 HomeKit Device 空覆盖桩（阻止 aiohomekit 发现加载，省 ~8 MB）",
            "description": "Ignored homekit_controller entries still pull aiohomekit on mDNS discovery. Install the empty override stub.",
            "description_zh": "已忽略的 homekit_controller 条目仍可能在 mDNS 发现时拉起 aiohomekit，安装空覆盖桩后重启即可释放。",
            "count": max(1, ignored_hkc_count),
            "domains": ["homekit_controller"],
            "safe": True,
            "action_kind": "apply",
            "apply_payload": {"install_stub_domains": ["homekit_controller"]},
            "estimated_mb": 8.0,
        })

    if "homekit" in active_domains:
        takeover_plan.append({
            "id": "takeover_homekit_hap",
            "title": "Take Over Apple HomeKit Bridge in Rust SmartCore",
            "title_zh": "由 SmartCore Rust 原生无损接管 HomeKit Bridge",
            "description": "Detected HA built-in homekit integration. Use SmartCore HomeKit lossless takeover to keep pairings & rooms.",
            "description_zh": "检测到内置 homekit 集成，可在「生态 / SmartCore」一键无损夺舍并保留所有苹果家庭配对与房间。",
            "count": 1,
            "domains": ["homekit"],
            "safe": False,
            "action_kind": "navigate",
            "target_view": "ecosystems",
            "estimated_mb": 10.0,
        })

    if "matter" in active_domains:
        takeover_plan.append({
            "id": "takeover_matter_bridge",
            "title": "Replace External Matter Hub with SmartCore Matter Bridge",
            "title_zh": "由 SmartCore 原生 Matter Bridge 接管内置 Matter",
            "description": "Detected built-in matter integration. Manage local multi-fabric Matter bridging inside UniHome SmartCore.",
            "description_zh": "检测到内置 matter 集成，可迁移至 UniHome SmartCore 内置原生 Matter 网关以减少外部进程。",
            "count": 1,
            "domains": ["matter"],
            "safe": False,
            "action_kind": "navigate",
            "target_view": "ecosystems",
            "estimated_mb": 8.0,
        })

    safe_disable_items = [
        *[x for x in redundant_entries if x.get("safe")],
        *[x for x in idle_entries if x.get("safe") and x.get("domain") not in _SAFE_IDLE_AUTO_EXCLUDE],
    ]
    if safe_disable_items:
        takeover_plan.append({
            "id": "disable_redundant_and_idle",
            "title": f"Disable {len(safe_disable_items)} Safe Redundant / Idle Integration(s)",
            "title_zh": f"停用 {len(safe_disable_items)} 个零引用冗余 / 闲置集成",
            "description": "All listed integrations have 0 active entities and 0 YAML/Lovelace/Assist references.",
            "description_zh": "以下集成当前均无活跃实体且未被 YAML / 看板 / Assist 引用，可安全停用。",
            "count": len(safe_disable_items),
            "domains": sorted({str(x.get("domain") or "") for x in safe_disable_items if x.get("domain")}),
            "safe": True,
            "action_kind": "apply",
            "apply_payload": {"disable_entry_ids": [str(x["entry_id"]) for x in safe_disable_items]},
            "estimated_mb": float(len(safe_disable_items) * 3),
        })

    if unused_custom_components:
        takeover_plan.append({
            "id": "archive_unused_custom_components",
            "title": f"Archive {len(unused_custom_components)} Unused custom_components Dir(s)",
            "title_zh": f"归档 {len(unused_custom_components)} 个未使用的 custom_components 目录",
            "description": "Unused custom integration folders generate startup loader warnings; archiving moves them into .unihome_backups/.",
            "description_zh": "未启用的第三方集成目录会在每次启动刷 loader 警告；归档后安全移入 .unihome_backups/。",
            "count": len(unused_custom_components),
            "domains": [c["domain"] for c in unused_custom_components],
            "safe": False,
            "action_kind": "apply",
            "apply_payload": {"archive_custom_components": [c["domain"] for c in unused_custom_components]},
            "estimated_mb": 0.5,
        })

    voice_found = sorted(active_domains & _VOICE_DOMAINS)
    if voice_found:
        takeover_plan.append({
            "id": "voice_pipeline_slim",
            "title": "Optional: Slim HA Assist / Voice Pipeline (~27 MB)",
            "title_zh": "可选瘦身：卸载 HA Assist 语音管线与本地意图库（省 ~27 MB）",
            "description": f"Active voice/pipeline modules: {', '.join(voice_found)}. On HA 2026.12+, also exclude voice platforms from bootstrap.py DEFAULT_INTEGRATIONS.",
            "description_zh": f"当前启用语音/对话模块：{', '.join(voice_found)}。HA 2026.12+ 需同时从 bootstrap.py DEFAULT_INTEGRATIONS 排除语音平台方可完全释放 ~21+ MB。",
            "count": len(voice_found),
            "domains": voice_found,
            "safe": False,
            "action_kind": "navigate",
            "target_view": "migrate",
            "target_subtab": "optimizer",
            "target_guide": "voice_pipeline_slim",
            "estimated_mb": 27.0,
        })

    if "mcp_server" in active_domains or "mcp" in sys.modules:
        takeover_plan.append({
            "id": "mcp_sidecar_offload",
            "title": "Optional: Offload Built-in mcp_server to Sidecar (~26 MB)",
            "title_zh": "可选瘦身：用轻量 sidecar 替代内置 mcp_server（省 ~26 MB）",
            "description": "Built-in mcp_server loads the heavy mcp Python SDK. Proxy /api/mcp & /mcp_server/* to a lightweight sidecar.",
            "description_zh": "内置 mcp_server 常驻占用 ~26–29 MB（mcp SDK + jsonschema）；改由独立轻量 sidecar 转发后可停用内置条目。",
            "count": 1,
            "domains": ["mcp_server"],
            "safe": False,
            "action_kind": "navigate",
            "target_view": "migrate",
            "target_subtab": "optimizer",
            "target_guide": "mcp_sidecar",
            "estimated_mb": 26.0,
        })

    recommended_safe_count = sum(1 for item in takeover_plan if item.get("safe"))
    estimated_savings_mb = round(sum(float(item.get("estimated_mb") or 0.0) for item in takeover_plan if item.get("safe")), 1)

    esphome_mdns_warning = bool(ignored_esphome_count > 0 and "aioesphomeapi" in sys.modules)
    guides = _build_guides(
        mem=mem,
        disk=disk,
        active_domains=active_domains,
        esphome_mdns_warning=esphome_mdns_warning,
    )

    opt_fn = getattr(rt, "option", None)
    raw_cfg = opt_fn("system_optimizer") if callable(opt_fn) else None
    default_cfg = DEFAULT_OPTIONS["system_optimizer"]
    cfg = dict(default_cfg)
    if isinstance(raw_cfg, Mapping):
        cfg["auto_trim_enabled"] = bool(raw_cfg.get("auto_trim_enabled", cfg["auto_trim_enabled"]))
        with contextlib.suppress(TypeError, ValueError):
            cfg["trim_interval_hours"] = max(1, min(168, int(raw_cfg.get("trim_interval_hours", cfg["trim_interval_hours"]))))

    return {
        "memory": mem,
        "storage": {
            "entity_registry_mb": disk.get("entity_registry_mb"),
            "recorder_db_mb": disk.get("recorder_db_mb"),
            "hacsfiles_count": hacsfiles_count,
            "assist_engines": disk.get("assist_engines") or [],
            "deleted_entities_total": deleted_entities_total,
            "deleted_entities_orphan": deleted_entities_orphan,
            "deleted_devices_total": deleted_devices_total,
            "deleted_devices_orphan": deleted_devices_orphan,
        },
        "esphome_mdns_warning": esphome_mdns_warning,
        "esphome_mdns_detail": {
            "ignored_esphome_count": ignored_esphome_count,
            "aioesphomeapi_loaded": "aioesphomeapi" in sys.modules,
        },
        "redundant_entries": redundant_entries,
        "idle_entries": idle_entries,
        "protected_entries": protected_entries,
        "disabled_entries": disabled_entries,
        "guides": guides,
        "auto_trim": cfg,
        "override_stubs": override_stubs,
        "unused_custom_components": unused_custom_components,
        "rust_io_hub": rust_io_hub,
        "takeover_plan": takeover_plan,
        "recommended_safe_count": recommended_safe_count,
        "estimated_savings_mb": estimated_savings_mb,
    }
async def async_apply_ha_optimization(
    hass: Any,
    rt: Any,
    payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute requested safe memory trim, orphan registry purge, stubs, archival, or takeovers."""
    data = payload or {}
    out: dict[str, Any] = {"ok": True}
    config_dir = ha_config_dir(hass)

    do_trim = bool(data.get("trim_memory", False))
    do_purge = bool(data.get("purge_deleted_registry", False))
    req_disable = [str(x).strip() for x in (data.get("disable_entry_ids") or ()) if str(x).strip()]
    req_enable = [str(x).strip() for x in (data.get("enable_entry_ids") or ()) if str(x).strip()]
    req_install_stubs = [str(x).strip() for x in (data.get("install_stub_domains") or ()) if str(x).strip()]
    req_remove_stubs = [str(x).strip() for x in (data.get("remove_stub_domains") or ()) if str(x).strip()]
    req_archive_cc = [str(x).strip() for x in (data.get("archive_custom_components") or ()) if str(x).strip()]

    if bool(data.get("apply_recommended_safe", False)):
        scan = await async_scan_ha_system(hass, rt)
        do_trim = True
        do_purge = True
        seen_dis = set(req_disable)
        for item in (*scan.get("redundant_entries", ()), *scan.get("idle_entries", ())):
            if not item.get("safe"):
                continue
            if item.get("domain") in _SAFE_IDLE_AUTO_EXCLUDE:
                continue
            eid = str(item.get("entry_id") or "").strip()
            if eid and eid not in seen_dis:
                seen_dis.add(eid)
                req_disable.append(eid)
        plan_ids = {p.get("id") for p in scan.get("takeover_plan", ())}
        if "install_esphome_stub" in plan_ids and "esphome" not in req_install_stubs:
            req_install_stubs.append("esphome")
        out["apply_recommended_safe"] = True

    if bool(data.get("adopt_switch_as_x", False)):
        def _load_sax() -> Any:
            from ..migration.switch_as_x import async_migrate_switch_as_x

            return async_migrate_switch_as_x

        migrate_sax = await run_blocking(hass, _load_sax)
        out["adopt_switch_as_x"] = await migrate_sax(hass, getattr(rt, "entry", None), apply_changes=True)

    if bool(data.get("adopt_router_wan", False)):
        from .router_wan import async_adopt_upnp_router_entities

        adopted = await async_adopt_upnp_router_entities(hass, getattr(rt, "entry", None))
        out["adopt_router_wan"] = {"adopted": adopted, "count": len(adopted)}

    if req_install_stubs or req_remove_stubs:
        stub_res: dict[str, str] = {}
        restart_req = False
        for dom in dict.fromkeys(req_install_stubs):
            status = await run_blocking(hass, _install_override_stub, config_dir, dom)
            stub_res[dom] = status
            if status == "installed":
                restart_req = True
        for dom in dict.fromkeys(req_remove_stubs):
            if dom in stub_res:
                continue
            status = await run_blocking(hass, _remove_override_stub, config_dir, dom)
            stub_res[dom] = status
            if status == "removed":
                restart_req = True
        out["stub_actions"] = stub_res
        if restart_req:
            out["restart_required"] = True

    if req_archive_cc:
        protected = {
            str(getattr(e, "domain", "") or "")
            for e in _entry_list(hass)
            if getattr(e, "domain", None)
            and getattr(e, "disabled_by", None) is None
            and not _is_entry_ignored(e)
        }
        protected.add(DOMAIN)
        out["archived_custom_components"] = await run_blocking(
            hass,
            _archive_custom_components_sync,
            config_dir,
            req_archive_cc,
            protected,
        )

    if do_trim:
        before = await run_blocking(hass, read_process_memory_info)
        trim_fn = getattr(rt, "async_trim_memory", None)
        if callable(trim_fn):
            allocator_info = await trim_fn()
        else:
            def _load_trim() -> tuple[Any, Any]:
                from ..runtime import _gc_and_trim_os_allocator, _trim_all_caches

                return _gc_and_trim_os_allocator, _trim_all_caches

            gc_trim_fn, trim_caches_fn = await run_blocking(hass, _load_trim)
            trim_caches_fn(getattr(getattr(rt, "stack", None), "spec_loader", None))
            allocator_info = await run_blocking(hass, gc_trim_fn)
        after = await run_blocking(hass, read_process_memory_info)
        before_rss = before.get("rss_mb")
        after_rss = after.get("rss_mb")
        freed_mb = (
            round(max(0.0, float(before_rss) - float(after_rss)), 2)
            if (
                isinstance(before_rss, (int, float))
                and isinstance(after_rss, (int, float))
                and not isinstance(before_rss, bool)
                and not isinstance(after_rss, bool)
                and math.isfinite(float(before_rss))
                and math.isfinite(float(after_rss))
            )
            else 0.0
        )
        out["trim_memory"] = {
            "rss_before_mb": before_rss,
            "rss_after_mb": after_rss,
            "freed_mb": freed_mb,
            "allocator_info": allocator_info,
        }

    if do_purge:
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
        all_entry_ids: set[str] = {
            str(getattr(e, "entry_id", "") or "")
            for e in _entry_list(hass)
            if getattr(e, "entry_id", None)
        }

        purged_entities = 0
        deleted_entities = getattr(ent_reg, "deleted_entities", None)
        if isinstance(deleted_entities, MutableMapping):
            ent_keys = [
                k for k, item in list(deleted_entities.items())
                if _is_orphaned_deleted_entity(item, all_entry_ids)
            ]
            for k in ent_keys:
                if deleted_entities.pop(k, None) is not None:
                    purged_entities += 1
            if purged_entities > 0:
                sched = getattr(ent_reg, "async_schedule_save", None)
                if callable(sched):
                    sched()

        purged_devices = 0
        deleted_devices = getattr(dev_reg, "_deleted_devices", None)
        if deleted_devices is None:
            deleted_devices = getattr(dev_reg, "deleted_devices", None)
        if isinstance(deleted_devices, MutableMapping):
            dev_keys = [
                k for k, item in list(deleted_devices.items())
                if _is_orphaned_deleted_device(item, all_entry_ids)
            ]
            for k in dev_keys:
                if deleted_devices.pop(k, None) is not None:
                    purged_devices += 1
            if purged_devices > 0:
                sched = getattr(dev_reg, "async_schedule_save", None)
                if callable(sched):
                    sched()

        out["purge_deleted_registry"] = {
            "purged_entities": purged_entities,
            "purged_devices": purged_devices,
        }

    disabled_ids: list[str] = []
    enabled_ids: list[str] = []
    skipped_entries: list[dict[str, str]] = []

    set_disabled = getattr(getattr(hass, "config_entries", None), "async_set_disabled_by", None)
    if (req_disable or req_enable) and callable(set_disabled):
        for eid in req_disable:
            entry = _find_entry(hass, eid)
            if entry is None:
                skipped_entries.append({"entry_id": eid, "reason": "not_found"})
                continue
            if getattr(entry, "domain", None) == DOMAIN:
                skipped_entries.append({"entry_id": eid, "reason": "cannot_disable_unihome"})
                continue
            await maybe_await(set_disabled(eid, ConfigEntryDisabler.USER))
            disabled_ids.append(eid)

        for eid in req_enable:
            entry = _find_entry(hass, eid)
            if entry is None:
                skipped_entries.append({"entry_id": eid, "reason": "not_found"})
                continue
            await maybe_await(set_disabled(eid, None))
            enabled_ids.append(eid)

    if req_disable or req_enable:
        out["disabled_entry_ids"] = disabled_ids
        out["enabled_entry_ids"] = enabled_ids
        out["skipped_entries"] = skipped_entries

    return out
