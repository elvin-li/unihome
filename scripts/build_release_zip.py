#!/usr/bin/env python3
"""Build a self-contained HACS release zip with ``custom_components/unihome`` at the zip root.

HACS (``zip_release`` in hacs.json) unpacks the zip into ``custom_components/unihome``.
To ensure offline, China-network, and ARM-box installations work without downloading source
archives from GitHub via pip, the pure-Python ``unihome`` core package is bundled inside
``_lib/unihome/`` and added to ``sys.path`` by ``_bootstrap.py``.

Usage: build_release_zip.py --tag v0.1.1 [--out dist/unihome.zip]
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "custom_components" / "unihome"
CORE_PKG = ROOT / "unihome"
CORE_REQUIREMENTS = ("cryptography>=41", "aiohttp>=3.9")
_SKIP_DIRS = {"__pycache__", ".pytest_cache", "_lib"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}
_SKIP_NAMES = {".DS_Store", "demo.html"}
_SKIP_CORE_NAMES = {".DS_Store", "README.md"}
_FIXED_TIME = (2020, 1, 1, 0, 0, 0)  # same bytes for the same input
_LEGAL_FILES: tuple[tuple[Path, str], ...] = (
    (ROOT / "LICENSE", "LICENSE"),
    (ROOT / "third_party" / "miot" / "LICENSE", "third_party/miot/LICENSE"),
    (ROOT / "third_party" / "miot" / "NOTICE.md", "third_party/miot/NOTICE.md"),
    (ROOT / "third_party" / "xg3" / "LICENSE.md", "third_party/xg3/LICENSE.md"),
    (ROOT / "third_party" / "xg3" / "NOTICE.md", "third_party/xg3/NOTICE.md"),
)


def manifest_version() -> str:
    return json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))["version"]


def stamped_manifest(tag: str) -> str:
    manifest = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    if tag != f"v{manifest['version']}":
        raise SystemExit(f"tag {tag} does not match manifest version v{manifest['version']}")
    reqs = list(manifest.get("requirements", []))
    for dep in CORE_REQUIREMENTS:
        if dep not in reqs:
            reqs.append(dep)
    manifest["requirements"] = reqs
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def _collect(base: Path, prefix: str = "", *, skip_names: set[str] | None = None) -> list[tuple[Path, str]]:
    bad_names = _SKIP_NAMES if skip_names is None else skip_names
    out: list[tuple[Path, str]] = []
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base)
        if not p.is_file() or _SKIP_DIRS & set(rel.parts):
            continue
        if p.suffix in _SKIP_SUFFIXES or p.name in bad_names:
            continue
        arcname = f"{prefix}/{rel.as_posix()}" if prefix else rel.as_posix()
        out.append((p, arcname))
    return out


def _entries() -> list[tuple[Path, str]]:
    entries = _collect(INTEGRATION) + _collect(CORE_PKG, "_lib/unihome", skip_names=_SKIP_CORE_NAMES)
    for src, arcname in _LEGAL_FILES:
        if not src.is_file():
            raise FileNotFoundError(f"required legal file missing: {src}")
        entries.append((src, arcname))
    return entries


def files() -> list[Path]:
    return [p for p, _ in _entries()]


def build(tag: str, out: Path) -> Path:
    manifest = stamped_manifest(tag)
    entries = _entries()
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p, name in entries:
            data = manifest.encode() if name == "manifest.json" else p.read_bytes()
            info = zipfile.ZipInfo(name, _FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tag", required=True, help="release tag, for example v0.1.1")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "unihome.zip")
    args = ap.parse_args(argv)
    out = build(args.tag, args.out)
    print(f"{out} ({out.stat().st_size} bytes, {len(files())} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
