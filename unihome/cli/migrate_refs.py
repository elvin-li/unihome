"""Read-only scan of YAML, include trees and dashboards for entity references."""

from __future__ import annotations

import contextlib
import os
import re
import stat
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .migrate_model import EntitySnapshot


_ENTITY_ID_RE = re.compile(r"\b([a-z_]+\.[a-z0-9_]+)\b")
_HEX32_RE = re.compile(r"\b([0-9a-fA-F]{32})\b")
_YAML_INCLUDE_RE = re.compile(
    r"!(include(?:_dir_(?:merge_)?(?:list|named))?)\s+([^\r\n#]+)"
)
_MAX_SCAN_FILE_BYTES = 16 * 1024 * 1024


def _read_text_checked(
    path: Path,
    base_resolved: Path,
    max_bytes: int = _MAX_SCAN_FILE_BYTES,
) -> tuple[str | None, str | None]:
    """Read a contained non-symlink text file up to ``max_bytes``."""
    try:
        resolved = path.resolve(strict=False)
    except OSError:
        return None, "unreadable"
    if not resolved.is_relative_to(base_resolved):
        return None, "outside_config_dir"
    if path.is_symlink():
        return None, "symlink_skipped"

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None, "unreadable"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "not_a_file"
        if st.st_size > max_bytes:
            return None, "file_too_large"
        chunks: list[bytes] = []
        total = 0
        while total <= max_bytes:
            chunk = os.read(fd, min(65536, max_bytes - total + 1))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > max_bytes:
            return None, "file_too_large"
        return b"".join(chunks).decode("utf-8", errors="ignore"), None
    except OSError:
        return None, "unreadable"
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


_SCAN_KIND_PREFIXES: tuple[tuple[str, str, str], ...] = (
    ("automations.yaml", "automations/", "automation"),
    ("scripts.yaml", "scripts/", "script"),
    ("scenes.yaml", "scenes/", "scene"),
)


def _infer_scan_kind(rel: str, fallback: str = "config") -> str:
    for exact, prefix, kind in _SCAN_KIND_PREFIXES:
        if rel == exact or rel.startswith(prefix):
            return kind
    if rel.startswith("packages/"):
        return "package"
    if rel.startswith(".storage/lovelace"):
        return "dashboard"
    return fallback


def _collect_scan_files(base: Path) -> tuple[list[tuple[str, str, str]], list[dict[str, Any]]]:
    """Discover YAML/dashboard files inside ``base``, following contained includes safely."""
    base_resolved = base.resolve()
    scanned: list[tuple[str, str, str]] = []
    unscanned: list[dict[str, Any]] = []
    seen_unscanned: set[tuple[str, str]] = set()
    visited_yaml: set[Path] = set()
    queue: deque[tuple[Path, str]] = deque()

    def add_unscanned(rel_path: str, reason: str) -> None:
        key = (rel_path, reason)
        if key not in seen_unscanned:
            seen_unscanned.add(key)
            unscanned.append({"file": rel_path, "reason": reason})

    def rel_label(p: Path) -> str:
        for root, target in ((base, p), (base_resolved, p.resolve(strict=False))):
            try:
                return target.relative_to(root).as_posix()
            except ValueError:
                pass
        return str(p)

    def resolve_contained(
        p: Path,
        *,
        outside_label: str | None = None,
        check_symlink: bool = True,
    ) -> Path | None:
        try:
            resolved = p.resolve(strict=False)
        except OSError:
            add_unscanned(outside_label or str(p), "unreadable")
            return None
        if not resolved.is_relative_to(base_resolved):
            label = outside_label or (p.name if p.is_symlink() else str(p))
            add_unscanned(label, "outside_config_dir")
            return None
        if check_symlink and p.is_symlink():
            add_unscanned(rel_label(p), "symlink_skipped")
            return None
        return resolved

    def enqueue_yaml(p: Path, kind_hint: str, *, required: bool = False) -> None:
        resolved = resolve_contained(p)
        if resolved is None:
            return
        if not p.exists():
            if required:
                add_unscanned(rel_label(p), "missing")
            return
        if p.is_file() and resolved not in visited_yaml:
            queue.append((p, kind_hint))

    def enqueue_dir_yaml(d: Path, kind_hint: str, *, required: bool = False) -> None:
        if resolve_contained(d, outside_label=str(d)) is None:
            return
        if not d.is_dir():
            if required:
                add_unscanned(rel_label(d), "missing_dir")
            return
        for child in sorted(d.rglob("*")):
            if child.suffix.lower() in (".yaml", ".yml") and (child.is_file() or child.is_symlink()):
                enqueue_yaml(child, kind_hint)

    for filename, kind_hint in (
        ("configuration.yaml", "config"),
        ("automations.yaml", "automation"),
        ("scripts.yaml", "script"),
        ("scenes.yaml", "scene"),
    ):
        enqueue_yaml(base / filename, kind_hint)
    for folder, kind_hint in (
        ("automations", "automation"),
        ("scripts", "script"),
        ("scenes", "scene"),
        ("packages", "package"),
    ):
        enqueue_dir_yaml(base / folder, kind_hint)

    while queue:
        path, kind_hint = queue.popleft()
        resolved = path.resolve(strict=False)
        if resolved in visited_yaml:
            continue
        visited_yaml.add(resolved)
        rel = rel_label(path)
        text, err = _read_text_checked(path, base_resolved)
        if text is None:
            if err:
                add_unscanned(rel, err)
            continue
        kind = _infer_scan_kind(rel, kind_hint)
        scanned.append((rel, kind, text))

        for line in text.splitlines():
            stripped = line.lstrip()
            if not stripped or stripped.startswith("#"):
                continue
            for inc in _YAML_INCLUDE_RE.finditer(line):
                directive = inc.group(1)
                raw_target = inc.group(2).strip().strip("\"'").strip()
                if not raw_target:
                    continue
                cand = path.parent / raw_target
                if resolve_contained(cand, outside_label=raw_target, check_symlink=False) is None:
                    continue
                if directive == "include":
                    enqueue_yaml(cand, kind, required=True)
                else:
                    enqueue_dir_yaml(cand, kind, required=True)

    storage_dir = base / ".storage"
    if storage_dir.is_dir():
        for p in sorted(storage_dir.glob("lovelace*")):
            if p.is_file() or p.is_symlink():
                rel = f".storage/{p.name}"
                text, err = _read_text_checked(p, base_resolved)
                if text is None:
                    if err:
                        add_unscanned(rel, err)
                    continue
                scanned.append((rel, "dashboard", text))

    return scanned, unscanned


def evaluate_references_for_options(
    references: Sequence[Mapping[str, Any]],
    *,
    rename_entity_ids: bool = True,
    disable_source_entities: bool = True,
    disable_source_entries: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Re-evaluate reference categories dynamically for migration options."""
    evaluated: list[dict[str, Any]] = []
    preserved: list[dict[str, Any]] = []
    needs_manual_update: list[dict[str, Any]] = []
    will_disable = disable_source_entities or disable_source_entries
    disabled_note = " and source will be disabled" if will_disable else ""

    for raw in references:
        item = dict(raw)
        ref_type = str(item.get("ref_type") or "entity_id")
        match_kind = str(item.get("match_kind") or "")
        eid = item.get("entity_id")
        target_eid = item.get("target_entity_id")

        if not match_kind:
            if ref_type == "device_id":
                match_kind = "device"
            elif item.get("status") == "preserved":
                match_kind = "exact"
            elif target_eid and eid and eid.split(".", 1)[0] != str(target_eid).split(".", 1)[0]:
                match_kind = "cross_domain"
            elif target_eid:
                match_kind = "exact"
            else:
                match_kind = "unmatched"

        category = "needs_manual_update"
        status = "rename_warning"
        warning: str | None = None
        if ref_type == "device_id":
            did = item.get("device_id") or ""
            tdid = item.get("target_device_id") or ""
            warning = (
                f"Device ID {did} belongs to source integration{disabled_note}; "
                f"update device triggers/actions to UniHome device {tdid}."
            )
        elif ref_type == "entity_registry_id":
            rid = item.get("registry_id") or ""
            warning = (
                f"Entity registry ID {rid} ({eid}) will not transfer to UniHome; "
                f"replace with entity_id {eid or target_eid}."
            )
        elif match_kind == "exact" and rename_entity_ids:
            category = "preserved"
            status = "preserved"
        elif match_kind == "cross_domain":
            warning = f"{eid} matched cross-domain target {target_eid}; update references manually."
        elif match_kind == "exact":
            warning = (
                f"{eid} will not be renamed (rename_entity_ids=False){disabled_note}; "
                f"update references to {target_eid}."
            )
        elif will_disable:
            warning = f"{eid} has no UniHome match and source will be disabled; automations/dashboards may break."
        else:
            warning = f"{eid} has no UniHome match; automations/dashboards may break if disabled."

        item.update(ref_type=ref_type, match_kind=match_kind, category=category, status=status, warning=warning)
        evaluated.append(item)
        (preserved if category == "preserved" else needs_manual_update).append(item)

    return evaluated, preserved, needs_manual_update


def _record_regex_counts(
    pattern: re.Pattern[str],
    text: str,
    rel: str,
    kind: str,
    locs: dict[str, list[dict[str, Any]]],
    *,
    normalize: Any = None,
    allowed: Mapping[str, Any] | set[str] | None = None,
) -> None:
    counts: dict[str, int] = {}
    for m in pattern.finditer(text):
        key = m.group(1)
        if normalize is not None:
            key = normalize(key)
        if allowed is not None and key not in allowed:
            continue
        counts[key] = counts.get(key, 0) + 1
    for key, cnt in sorted(counts.items()):
        locs.setdefault(key, []).append({"file": rel, "kind": kind, "count": cnt})


def scan_references_report(
    config_dir: str | Path,
    source_entity_ids: Iterable[str],
    *,
    matches_by_source: Mapping[str, Mapping[str, Any]] | None = None,
    cross_by_source: Mapping[str, Mapping[str, Any]] | None = None,
    source_entities: Sequence[EntitySnapshot] | None = None,
    device_matches: Mapping[str, Any] | None = None,
    rename_entity_ids: bool = True,
    disable_source_entities: bool = True,
    disable_source_entries: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read-only scan of HA YAML/include trees and dashboards, returning ``(references, unscanned)``."""
    base = Path(config_dir)
    if not base.is_dir():
        return [], []
    wanted_eids = set(source_entity_ids)
    reg_id_to_entity: dict[str, EntitySnapshot] = {}
    for se in source_entities or ():
        wanted_eids.add(se.entity_id)
        if se.registry_id and _HEX32_RE.fullmatch(se.registry_id):
            reg_id_to_entity[se.registry_id.lower()] = se

    matched_dev_targets: dict[str, str] = {}
    for s_did, val in (device_matches or {}).items():
        if isinstance(val, tuple) and val:
            matched_dev_targets[str(s_did)] = str(val[0].id)
        elif isinstance(val, Mapping) and val.get("target_device_id"):
            matched_dev_targets[str(s_did)] = str(val["target_device_id"])

    if not wanted_eids and not reg_id_to_entity and not matched_dev_targets:
        return [], []

    scanned_files, unscanned = _collect_scan_files(base)

    dev_re: re.Pattern[str] | None = None
    if matched_dev_targets:
        ordered_dids = sorted(matched_dev_targets, key=len, reverse=True)
        dev_re = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(d) for d in ordered_dids) + r")(?![A-Za-z0-9_])")

    eid_locs: dict[str, list[dict[str, Any]]] = {}
    reg_locs: dict[str, list[dict[str, Any]]] = {}
    dev_locs: dict[str, list[dict[str, Any]]] = {}

    for rel, kind, text in scanned_files:
        if not text:
            continue
        if wanted_eids:
            _record_regex_counts(_ENTITY_ID_RE, text, rel, kind, eid_locs, allowed=wanted_eids)
        if reg_id_to_entity:
            _record_regex_counts(_HEX32_RE, text, rel, kind, reg_locs, normalize=str.lower, allowed=reg_id_to_entity)
        if dev_re is not None:
            _record_regex_counts(dev_re, text, rel, kind, dev_locs)

    matches_by_source = matches_by_source or {}
    cross_by_source = cross_by_source or {}
    raw_items: list[dict[str, Any]] = []

    def _entity_match_info(eid: str) -> tuple[str, str | None]:
        if eid in matches_by_source:
            return "exact", matches_by_source[eid]["target_entity_id"]
        if eid in cross_by_source:
            return "cross_domain", cross_by_source[eid]["target_entity_id"]
        return "unmatched", None

    for eid in sorted(eid_locs):
        mkind, target_eid = _entity_match_info(eid)
        raw_items.append({
            "entity_id": eid,
            "ref_type": "entity_id",
            "match_kind": mkind,
            "target_entity_id": target_eid,
            "locations": eid_locs[eid],
        })

    for hid in sorted(reg_locs):
        se = reg_id_to_entity[hid]
        mkind, target_eid = _entity_match_info(se.entity_id)
        raw_items.append({
            "entity_id": se.entity_id,
            "registry_id": se.registry_id,
            "ref_type": "entity_registry_id",
            "match_kind": mkind,
            "target_entity_id": target_eid,
            "locations": reg_locs[hid],
        })

    raw_items.extend(
        {
            "entity_id": None,
            "device_id": did,
            "target_device_id": matched_dev_targets[did],
            "ref_type": "device_id",
            "match_kind": "device",
            "target_entity_id": None,
            "locations": dev_locs[did],
        }
        for did in sorted(dev_locs)
    )

    evaluated, _, _ = evaluate_references_for_options(
        raw_items,
        rename_entity_ids=rename_entity_ids,
        disable_source_entities=disable_source_entities,
        disable_source_entries=disable_source_entries,
    )
    return evaluated, unscanned


def scan_references(
    config_dir: str | Path,
    source_entity_ids: Iterable[str],
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """Read-only scan of HA automations, scripts, scenes, packages, and Lovelace dashboards."""
    refs, _ = scan_references_report(config_dir, source_entity_ids, **kwargs)
    return refs
