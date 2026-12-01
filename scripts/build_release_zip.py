#!/usr/bin/env python3
"""Build the HACS release zip: the contents of custom_components/unihome at the zip root.

HACS (``zip_release`` in hacs.json) unpacks the zip into ``custom_components/unihome``.
The integration imports the ``unihome`` package, which lives outside that folder, so the
zip's manifest gets a ``requirements`` entry that points Home Assistant at the source
archive of the same tag. The manifest in the repository is not changed.

Usage: build_release_zip.py --tag v0.1.0 [--out dist/unihome.zip]
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "custom_components" / "unihome"
REPO = "elvin-li/unihome"
_SKIP_DIRS = {"__pycache__", ".pytest_cache"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}
_SKIP_NAMES = {".DS_Store"}
_FIXED_TIME = (2020, 1, 1, 0, 0, 0)  # same bytes for the same input


def manifest_version() -> str:
    return json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))["version"]


def stamped_manifest(tag: str) -> str:
    manifest = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    if tag != f"v{manifest['version']}":
        raise SystemExit(f"tag {tag} does not match manifest version v{manifest['version']}")
    archive = f"https://github.com/{REPO}/archive/refs/tags/{tag}.zip"
    manifest["requirements"] = [*manifest.get("requirements", []), f"unihome @ {archive}"]
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def files() -> list[Path]:
    out = []
    for p in sorted(INTEGRATION.rglob("*")):
        rel = p.relative_to(INTEGRATION)
        if not p.is_file() or _SKIP_DIRS & set(rel.parts):
            continue
        if p.suffix in _SKIP_SUFFIXES or p.name in _SKIP_NAMES:
            continue
        out.append(p)
    return out


def build(tag: str, out: Path) -> Path:
    manifest = stamped_manifest(tag)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files():
            name = p.relative_to(INTEGRATION).as_posix()
            data = manifest.encode() if name == "manifest.json" else p.read_bytes()
            info = zipfile.ZipInfo(name, _FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tag", required=True, help="release tag, for example v0.1.0")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "unihome.zip")
    args = ap.parse_args(argv)
    out = build(args.tag, args.out)
    print(f"{out} ({out.stat().st_size} bytes, {len(files())} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
