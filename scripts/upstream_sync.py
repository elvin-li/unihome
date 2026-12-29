#!/usr/bin/env python3
"""Check the three upstream projects for changes since the last sync.

Reads third_party/UPSTREAMS.json, asks the GitHub compare API what changed in
each watched path since `synced_sha`, and writes a Markdown report. It never
copies upstream code. For `clean-room` upstreams it lists file names and commit
titles only, so nobody pastes restricted code by accident.

    python scripts/upstream_sync.py                 # report to stdout
    python scripts/upstream_sync.py --out report.md # write file
    python scripts/upstream_sync.py --bump xg3      # mark xg3 as synced to its HEAD

Env: GITHUB_TOKEN (optional, raises the rate limit). Stdlib only.
Exit code 0 = no changes, 10 = changes found (CI opens an issue), 1 = error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CFG = ROOT / "third_party" / "UPSTREAMS.json"
API = "https://api.github.com"


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "unihome-upstream-sync"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def head_sha(repo: str, branch: str) -> str:
    return _get(f"{API}/repos/{repo}/commits/{branch}")["sha"]


def changes(up: dict) -> dict:
    """Return {'head', 'commits': [(sha7, title)], 'files': [(status, path)]}."""
    head = head_sha(up["repo"], up["branch"])
    if head == up["synced_sha"]:
        return {"head": head, "commits": [], "files": []}
    cmp = _get(f"{API}/repos/{up['repo']}/compare/{up['synced_sha']}...{head}")
    watch = tuple(up["watch"])
    files = [(f["status"], f["filename"]) for f in cmp.get("files", [])
             if f["filename"].startswith(watch)]
    commits = [(c["sha"][:7], c["commit"]["message"].splitlines()[0][:100])
               for c in cmp.get("commits", [])]
    return {"head": head, "commits": commits if files else [], "files": files}


def report(cfg: dict) -> tuple[str, bool]:
    out = ["# Upstream sync report", ""]
    any_change = False
    for up in cfg["upstreams"]:
        ch = changes(up)
        out.append(f"## {up['name']}: [{up['repo']}](https://github.com/{up['repo']}) ({up['license']}, {up['mode']})")
        if not ch["files"]:
            out += ["No changes in watched paths.", ""]
            continue
        any_change = True
        out.append(f"`{up['synced_sha'][:7]}` -> `{ch['head'][:7]}`, maps to: "
                   + ", ".join(f"`{m}`" for m in up["maps_to"]))
        if up["mode"] == "clean-room":
            out.append("> Clean-room: read for protocol facts only; write original code. Do not copy.")
        out.append("")
        out += [f"- {s} `{p}`" for s, p in ch["files"]]
        commits = ch["commits"]
        out += ["", f"Commits ({len(commits)} total):"] + [f"- `{s}` {t}" for s, t in commits] + [""]
    return "\n".join(out), any_change


def bump(cfg: dict, name: str) -> None:
    for up in cfg["upstreams"]:
        if up["name"] == name:
            up["synced_sha"] = head_sha(up["repo"], up["branch"])
            CFG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
            print(f"{name} synced to {up['synced_sha'][:7]}")
            return
    sys.exit(f"unknown upstream {name}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--bump")
    a = ap.parse_args()
    cfg = json.loads(CFG.read_text())
    if a.bump:
        bump(cfg, a.bump)
        return 0
    text, changed = report(cfg)
    if a.out:
        Path(a.out).write_text(text)
    else:
        print(text)
    return 10 if changed else 0


if __name__ == "__main__":
    sys.exit(main())
