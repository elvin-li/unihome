#!/usr/bin/env python3
"""Cross-chat collaborative discovery, ownership registry, and peer diff scanner.

Coordinates shared components across sibling smart-home repositories using an
atomic file-locked JSONL ledger in ``.collab/`` while keeping each repository
strictly isolated in its own write scope.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime
import fcntl
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = REPO_ROOT / ".collab"

OWNERSHIP_MATRIX: dict[str, dict[str, Any]] = {
    "ble_sig_mesh": {
        "upstream": "esphome-xiaomi-mesh",
        "conversation_id": "",
        "repo": "../esphome-xiaomi-mesh",
        "upstream_paths": ("xiaomi_mesh/",),
        "scope": (
            "SIG BLE Mesh 1.0 & Xiaomi Mesh 2.0 crypto (k1..k4, _ecb_cipher LRU, "
            "cache-key isolation, Light HSL & multi-brand BLE Mesh models, GATT proxy "
            "SAR, post-command ACK retry, MiBeacon v3/v5)"
        ),
        "consumers": {
            "unihome": ("unihome/ble/", "unihome/transports/esphome_mesh/"),
            "xiaomihub": ("lan/esphome/", "mesh/"),
        },
    },
    "zhonghong_vrf": {
        "upstream": "zhonghong-local",
        "conversation_id": "",
        "repo": "../zhonghong-local",
        "upstream_paths": ("custom_components/zhonghong_local/transport/",),
        "scope": (
            "ZhongHong B17/SuperGateway UDP 43708 / TCP 9999 wire protocol, "
            "zero-copy FrameReader cursor, 0ms TCP EOF detection, ST_BUS gating"
        ),
        "consumers": {
            "unihome": ("unihome/platforms/zhonghong/",),
        },
    },
    "haier_uss_local": {
        "upstream": "haier",
        "conversation_id": "",
        "repo": "../haier",
        "upstream_paths": ("custom_components/haier/core/local/",),
        "scope": (
            "Haier uHome / uSS v2 TCP 56800 local frame codec, key client, "
            "session keepalive, and digital-model attribute mapping"
        ),
        "consumers": {
            "unihome": ("unihome/platforms/haier/",),
        },
    },
    "xiaomi_hubs_miio": {
        "upstream": "xiaomihub",
        "conversation_id": "",
        "repo": "../xiaomihub",
        "upstream_paths": ("lan/", "lib/", "ot/"),
        "scope": (
            "Xiaomi Central Hub MIPS TLS/SSH link, MiIO LAN packet/probe pruning, "
            "CoreBluetooth native heap leak guard, and safe atomic file I/O"
        ),
        "consumers": {
            "unihome": (
                "unihome/transports/xiaomihub/",
                "unihome/transports/central_mips/",
                "unihome/transports/miio_lan/",
                "unihome/transports/gateway_root/",
                "unihome/core/_io.py",
            ),
        },
    },
    "multibrand_wifi_lan_and_ha_panel": {
        "upstream": "unihome",
        "conversation_id": "",
        "repo": ".",
        "upstream_paths": (
            "unihome/platforms/",
            "custom_components/unihome/ecosystems/",
            "custom_components/unihome/frontend/",
        ),
        "scope": (
            "Multi-brand Wi-Fi/Ethernet local LAN platforms (_lan_common.py, "
            "BaseLanPlatformTransport 0.8s coalesced readback & adaptive offline backoff, "
            "gree/midea/daikin/broadlink/tuya/homeconnect/aqara/tplink/shelly/yeelight/wiz/hue), "
            "HA 2026.9+ _unrecorded_attributes / zero-scan fast path / fast_copy, "
            "and Modern Web Guidance frontend patterns"
        ),
        "consumers": {
            "esphome-xiaomi-mesh": ("custom_components/esphome_xiaomi_mesh/",),
            "zhonghong-local": ("custom_components/zhonghong_local/",),
            "xiaomihub": ("custom_components/", "lan/"),
            "haier": ("custom_components/haier/",),
        },
    },
}


def _load_peer_overrides(root: Path = DEFAULT_ROOT) -> dict[str, dict[str, str]]:
    peers_file = root / "peers.json"
    if not peers_file.is_file():
        return {}
    try:
        raw = json.loads(peers_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, dict[str, str]] = {}
    for proj, val in raw.items():
        if isinstance(val, str) and val.strip():
            out[str(proj)] = {"repo": val.strip()}
        elif isinstance(val, Mapping):
            rec: dict[str, str] = {}
            if isinstance(val.get("repo"), str) and val["repo"].strip():
                rec["repo"] = val["repo"].strip()
            if isinstance(val.get("conversation_id"), str):
                rec["conversation_id"] = val["conversation_id"].strip()
            if rec:
                out[str(proj)] = rec
    return out


def _resolve_peer_repos(root: Path = DEFAULT_ROOT) -> dict[str, Path]:
    overrides = _load_peer_overrides(root)
    resolved: dict[str, Path] = {}
    for spec in OWNERSHIP_MATRIX.values():
        proj = str(spec["upstream"])
        ov = overrides.get(proj, {})
        raw_repo = ov.get("repo") or str(spec["repo"])
        p = Path(raw_repo)
        resolved[proj] = p if p.is_absolute() else (REPO_ROOT / p).resolve()
    return resolved


PEER_REPOS: dict[str, Path] = _resolve_peer_repos(DEFAULT_ROOT)


@dataclass(frozen=True, slots=True)
class PeerSnapshot:
    """Read-only git status and recent commit digest for one peer repository."""

    project: str
    repo: str
    exists: bool
    branch: str = ""
    head: str = ""
    modified_files: tuple[str, ...] = ()
    recent_commits: tuple[str, ...] = ()
    diff_stat: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project,
            "repo": self.repo,
            "exists": self.exists,
            "branch": self.branch,
            "head": self.head,
            "modified_files": list(self.modified_files),
            "recent_commits": list(self.recent_commits),
            "diff_stat": self.diff_stat,
        }


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _matrix_payload(root: Path = DEFAULT_ROOT) -> dict[str, Any]:
    overrides = _load_peer_overrides(root)
    return {
        key: {
            "upstream": spec["upstream"],
            "conversation_id": overrides.get(spec["upstream"], {}).get(
                "conversation_id", spec["conversation_id"]
            ),
            "repo": overrides.get(spec["upstream"], {}).get("repo", spec["repo"]),
            "upstream_paths": list(spec["upstream_paths"]),
            "scope": spec["scope"],
            "consumers": {k: list(v) for k, v in spec["consumers"].items()},
        }
        for key, spec in OWNERSHIP_MATRIX.items()
    }


def _read_findings_unlocked(findings_path: Path) -> list[dict[str, Any]]:
    if not findings_path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in findings_path.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = line.strip()
        if not raw:
            continue
        with contextlib.suppress(json.JSONDecodeError):
            obj = json.loads(raw)
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def _read_cursors_unlocked(cursors_path: Path) -> dict[str, int]:
    if not cursors_path.exists():
        return {}
    with contextlib.suppress(json.JSONDecodeError, OSError):
        raw = json.loads(cursors_path.read_text(encoding="utf-8"))
        if isinstance(raw, Mapping):
            return {str(k): int(v) for k, v in raw.items() if isinstance(v, (int, float))}
    return {}


def _write_json_atomic(path: Path, payload: Any) -> None:
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


@contextlib.contextmanager
def _locked_hub(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".lock"
    with lock_path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def init_hub(root: Path = DEFAULT_ROOT) -> dict[str, Any]:
    """Initialize ``.collab/`` state files and return the ownership matrix path info."""
    with _locked_hub(root):
        matrix_path = root / "ownership_matrix.json"
        findings_path = root / "findings.jsonl"
        cursors_path = root / "cursors.json"
        _write_json_atomic(matrix_path, _matrix_payload())
        if not findings_path.exists():
            findings_path.write_text("", encoding="utf-8")
        if not cursors_path.exists():
            _write_json_atomic(cursors_path, {})
    return {
        "root": str(root),
        "matrix": str(matrix_path),
        "findings": str(findings_path),
        "cursors": str(cursors_path),
    }


def publish_finding(
    root: Path = DEFAULT_ROOT,
    *,
    source: str,
    component: str,
    kind: str,
    title: str,
    summary: str,
    files: Sequence[str] = (),
    targets: Sequence[str] = ("all",),
    dedup_key: str = "",
) -> dict[str, Any]:
    """Append one finding record under an exclusive file lock and return it."""
    clean_files = [str(f).strip() for f in files if str(f).strip()]
    clean_targets = [str(t).strip() for t in targets if str(t).strip()] or ["all"]
    with _locked_hub(root):
        findings_path = root / "findings.jsonl"
        existing = _read_findings_unlocked(findings_path)
        if dedup_key:
            for item in existing:
                if item.get("dedup_key") == dedup_key:
                    return item
        next_seq = (max((int(item.get("seq", 0)) for item in existing), default=0)) + 1
        record: dict[str, Any] = {
            "seq": next_seq,
            "ts": _now_iso(),
            "from": source.strip(),
            "component": component.strip(),
            "kind": kind.strip(),
            "title": title.strip(),
            "summary": summary.strip(),
            "files": clean_files,
            "targets": clean_targets,
        }
        if dedup_key:
            record["dedup_key"] = dedup_key
        with findings_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def pull_findings(
    root: Path = DEFAULT_ROOT,
    *,
    consumer: str,
    since: int | None = None,
    ack: bool = False,
) -> list[dict[str, Any]]:
    """Return findings targeting *consumer* (or ``'all'``) after *since* or stored cursor."""
    target = consumer.strip()
    with _locked_hub(root):
        findings = _read_findings_unlocked(root / "findings.jsonl")
        cursors_path = root / "cursors.json"
        cursors = _read_cursors_unlocked(cursors_path)
        floor = cursors.get(target, 0) if since is None else int(since)
        matched = [
            item
            for item in findings
            if int(item.get("seq", 0)) > floor
            and item.get("from") != target
            and ("all" in (item.get("targets") or ()) or target in (item.get("targets") or ()))
        ]
        if ack and findings:
            latest = max(int(item.get("seq", 0)) for item in findings)
            if latest > cursors.get(target, 0):
                cursors[target] = latest
                _write_json_atomic(cursors_path, cursors)
    return matched


def _run_git(repo: Path, args: Sequence[str]) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return res.stdout.rstrip("\r\n") if res.returncode == 0 else ""


def scan_peer_repo(project: str, repo: Path) -> PeerSnapshot:
    """Inspect a repository with read-only git commands and return its digest."""
    if not (repo / ".git").exists():
        return PeerSnapshot(project=project, repo=str(repo), exists=False)
    branch = _run_git(repo, ("rev-parse", "--abbrev-ref", "HEAD"))
    head = _run_git(repo, ("rev-parse", "--short", "HEAD"))
    status_raw = _run_git(repo, ("status", "--porcelain"))
    modified = tuple(
        line[3:].strip()
        for line in status_raw.splitlines()
        if line.strip()
    )
    log_raw = _run_git(repo, ("log", "-n", "3", "--oneline"))
    commits = tuple(line.strip() for line in log_raw.splitlines() if line.strip())
    diff_stat = _run_git(repo, ("diff", "--stat", "--compact-summary"))
    return PeerSnapshot(
        project=project,
        repo=str(repo),
        exists=True,
        branch=branch,
        head=head,
        modified_files=modified,
        recent_commits=commits,
        diff_stat=diff_stat,
    )


def scan_peers(
    root: Path = DEFAULT_ROOT,
    *,
    repos: Mapping[str, Path] | None = None,
    publish_new: bool = False,
) -> list[PeerSnapshot]:
    """Scan all registered repositories and optionally publish new diff digests."""
    repo_map = _resolve_peer_repos(root) if repos is None else repos
    snaps = [scan_peer_repo(proj, path) for proj, path in repo_map.items()]
    if publish_new:
        comp_by_proj = {spec["upstream"]: comp for comp, spec in OWNERSHIP_MATRIX.items()}
        for snap in snaps:
            if not snap.exists or not (snap.modified_files or snap.recent_commits):
                continue
            head_tag = snap.head or "no-head"
            digest_files = list(snap.modified_files[:12])
            summary_parts = []
            if snap.recent_commits:
                summary_parts.append(f"HEAD: {snap.recent_commits[0]}")
            if snap.modified_files:
                summary_parts.append(f"{len(snap.modified_files)} modified working files")
            dedup = f"scan:{snap.project}:{head_tag}:{len(snap.modified_files)}"
            publish_finding(
                root,
                source=snap.project,
                component=comp_by_proj.get(snap.project, snap.project),
                kind="sync",
                title=f"{snap.project} active branch {snap.branch} ({head_tag})",
                summary="; ".join(summary_parts),
                files=digest_files,
                targets=("all",),
                dedup_key=dedup,
            )
    return snaps


def hub_status(
    root: Path = DEFAULT_ROOT, *, repos: Mapping[str, Path] | None = None
) -> dict[str, Any]:
    """Return full status snapshot: findings total, per-project unread count, and peer repos."""
    repo_map = _resolve_peer_repos(root) if repos is None else repos
    with _locked_hub(root):
        findings = _read_findings_unlocked(root / "findings.jsonl")
        cursors = _read_cursors_unlocked(root / "cursors.json")
    unread: dict[str, int] = {}
    for proj in repo_map:
        floor = cursors.get(proj, 0)
        unread[proj] = sum(
            1
            for item in findings
            if int(item.get("seq", 0)) > floor
            and item.get("from") != proj
            and ("all" in (item.get("targets") or ()) or proj in (item.get("targets") or ()))
        )
    snaps = [s.to_dict() for s in scan_peers(root, repos=repo_map, publish_new=False)]
    return {
        "root": str(root),
        "total_findings": len(findings),
        "cursors": cursors,
        "unread_by_project": unread,
        "ownership_components": list(OWNERSHIP_MATRIX),
        "peers": snaps,
    }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Cross-chat smart-home collaboration hub.")
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="Collaboration ledger dir")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Initialize ownership matrix and ledger files")

    pub = sub.add_parser("publish", help="Publish a reusable discovery to peers")
    pub.add_argument("--from", dest="source", required=True)
    pub.add_argument("--component", required=True)
    pub.add_argument("--kind", required=True)
    pub.add_argument("--title", required=True)
    pub.add_argument("--summary", required=True)
    pub.add_argument("--files", default="")
    pub.add_argument("--targets", default="all")
    pub.add_argument("--dedup-key", default="")

    pul = sub.add_parser("pull", help="Pull unread findings for a peer project")
    pul.add_argument("--for", dest="consumer", required=True)
    pul.add_argument("--since", type=int, default=None)
    pul.add_argument("--ack", action="store_true")

    scn = sub.add_parser("scan-peers", help="Read-only scan of all peer git repositories")
    scn.add_argument("--publish-new", action="store_true")

    sub.add_parser("status", help="Show ownership matrix, unread counts, and peer status")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.cmd == "init":
        out: Any = init_hub(args.root)
    elif args.cmd == "publish":
        out = publish_finding(
            args.root,
            source=args.source,
            component=args.component,
            kind=args.kind,
            title=args.title,
            summary=args.summary,
            files=[x for x in args.files.split(",") if x.strip()],
            targets=[x for x in args.targets.split(",") if x.strip()],
            dedup_key=args.dedup_key,
        )
    elif args.cmd == "pull":
        out = pull_findings(args.root, consumer=args.consumer, since=args.since, ack=args.ack)
    elif args.cmd == "scan-peers":
        out = [s.to_dict() for s in scan_peers(args.root, publish_new=args.publish_new)]
    else:
        out = hub_status(args.root)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
