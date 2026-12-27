"""Optional Xiaomi SmartCamera cloud event clip local archiving, pruning, and HTTP playback."""
from __future__ import annotations



import asyncio
import base64
import contextlib
from unihome.net import jsonwire
import logging
import math
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from aiohttp import ClientTimeout, hdrs, web
from homeassistant.helpers import device_registry as dr, entity_registry as er

from unihome.core.device_classify import CAMERA_MODEL_TOKENS, NON_MIOT_DID_PREFIXES
from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.net.engine import read_bounded_response
from unihome.transports.cloud.legacy import _is_allowed_xiaomi_url
from unihome.transports.cloud.regions import CloudEndpoints

from .._util import get_device_by_did, iter_entity_entries, run_blocking
from ..const import DOMAIN
from .go2rtc import scrub_media_url

try:
    _nc_arc = get_native_core()
    _NATIVE_AES_CBC_LENIENT = getattr(_nc_arc, "decrypt_aes128_cbc_lenient_py", None)
    _NATIVE_AES_CBC_DECRYPT = getattr(_nc_arc, "aes_cbc_decrypt", None)
    _NATIVE_REMUX_TS_TO_MP4 = getattr(_nc_arc, "remux_ts_segments_to_mp4_py", None)
    _NATIVE_HLS_REMUXER_CLS = getattr(_nc_arc, "HlsArchiveRemuxer", None)
except NativeKernelUnavailableError:
    _NATIVE_AES_CBC_LENIENT = None
    _NATIVE_AES_CBC_DECRYPT = None
    _NATIVE_REMUX_TS_TO_MP4 = None
    _NATIVE_HLS_REMUXER_CLS = None
_LOG = logging.getLogger(__name__)
EVENT_CLIP_SAVED = "unihome_video_clip_saved"
CLIP_VIEW_URL_PREFIX = "/api/unihome/video/clip"
DEFAULT_ARCHIVE_OPTIONS: dict[str, Any] = {
    "enabled": False,
    "storage_dir": "",
    "max_mb": 2048,
    "max_days": 30,
    "max_files": 0,
    "selection_mode": "all",
    "devices": [],
    "device_overrides": {},
    "poll_interval_s": 300,
    "save_thumbnail": True,
}
SAFE_DID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
CLIP_STEM_RE = re.compile(r"^\d{8}_\d{6}_[A-Za-z0-9_-]{1,48}$")
CLIP_FILE_RE = re.compile(r"^\d{8}_\d{6}_[A-Za-z0-9_-]{1,48}\.(?:mp4|jpg)$")
_MAX_SEGMENTS_PER_CLIP = 120
_MAX_SEGMENT_BYTES = 16 * 1024 * 1024
_MAX_CLIP_BYTES_HARD = 128 * 1024 * 1024
_MAX_KEY_BYTES = 64
_MAX_SIDECAR_BYTES = 4096
_MAX_SEEN_CLIPS = 8192
_MAX_DELETED_CLIPS = 4096
_FOLLOWUP_HANDLE_KEY = "__followup__"
_EVENT_DEBOUNCE_S = 12.0
_INCOMPLETE_RETRY_S = 15.0
_INITIAL_SYNC_DELAY_S = 5.0
_FFMPEG_TIMEOUT_S = 60.0
_FORBIDDEN_EXACT_DIRS: frozenset[Path] = frozenset({
    Path("/"),
    Path("/etc"),
    Path("/usr"),
    Path("/bin"),
    Path("/sbin"),
    Path("/System"),
    Path("/Library"),
    Path("/var"),
    Path("/proc"),
    Path("/sys"),
    Path("/dev"),
    Path("/private/etc"),
    Path("/private/var"),
})
_CAMERA_MODEL_TOKENS = CAMERA_MODEL_TOKENS
_CAMERA_SPEC_SERVICES = (":camera-control:", ":video-doorbell:", ":p2p-stream:")
_CAMERA_SPEC_SERVICE_NAMES = frozenset({"camera-control", "video-doorbell", "p2p-stream"})
_NON_CLOUD_PREFIXES = NON_MIOT_DID_PREFIXES
_EXT_KEY_METHOD_RE = re.compile(r'METHOD=([A-Za-z0-9_-]+)')
_EXT_KEY_URI_RE = re.compile(r'URI="([^"]+)"')
_EXT_KEY_IV_RE = re.compile(r'IV=0x([0-9a-fA-F]+)')
@dataclass(slots=True)
class HlsSegment:
    """One media segment parsed from an HLS ``.m3u8`` playlist."""

    url: str
    duration: float
    key_method: str
    key_uri: str | None
    iv: bytes
    sequence: int
def _clamp_int(raw: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(raw, bool):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, val))
def normalize_archive_options(raw: Any) -> dict[str, Any]:
    """Return validated, clamped local video clip archive options."""
    src = raw if isinstance(raw, Mapping) else {}
    raw_dir = str(src.get("storage_dir") or "").replace("\x00", "").strip()[:512]
    max_mb = _clamp_int(src.get("max_mb", DEFAULT_ARCHIVE_OPTIONS["max_mb"]), 2048, 50, 1_048_576)
    max_days = _clamp_int(src.get("max_days", DEFAULT_ARCHIVE_OPTIONS["max_days"]), 30, 0, 3650)
    max_files = _clamp_int(src.get("max_files", DEFAULT_ARCHIVE_OPTIONS["max_files"]), 0, 0, 100_000)
    poll_default = int(DEFAULT_ARCHIVE_OPTIONS["poll_interval_s"])
    poll_val = _clamp_int(src.get("poll_interval_s", poll_default), poll_default, -1, 86400)
    poll_s = 0 if poll_val <= 0 else max(60, poll_val)

    raw_devs = src.get("devices")
    devices: list[str] = []
    if isinstance(raw_devs, (list, tuple, set)):
        seen: set[str] = set()
        for item in raw_devs:
            did = str(item or "").strip()[:64]
            if did and did not in seen:
                seen.add(did)
                devices.append(did)
                if len(devices) >= 64:
                    break

    raw_mode = str(src.get("selection_mode") or "").strip().lower()
    selection_mode = raw_mode if raw_mode in ("all", "selected") else ("selected" if devices else "all")

    raw_ov_map = src.get("device_overrides")
    device_overrides: dict[str, dict[str, int]] = {}
    if isinstance(raw_ov_map, Mapping):
        for raw_did, raw_ov in raw_ov_map.items():
            did_k = str(raw_did or "").strip()[:64]
            if not did_k or not isinstance(raw_ov, Mapping):
                continue
            cleaned: dict[str, int] = {}
            v_mb = raw_ov.get("max_mb")
            if v_mb not in (None, "", 0, "0"):
                clamped_mb = _clamp_int(v_mb, 0, 50, 1_048_576)
                if clamped_mb > 0:
                    cleaned["max_mb"] = clamped_mb
            for key, default, hi in (("max_days", 30, 3650), ("max_files", 0, 100_000)):
                raw_v = raw_ov.get(key)
                if raw_v in (None, "") or isinstance(raw_v, bool):
                    continue
                try:
                    if int(raw_v) >= 0:
                        cleaned[key] = _clamp_int(raw_v, default, 0, hi)
                except (TypeError, ValueError, OverflowError):
                    pass
            if cleaned:
                device_overrides[did_k] = cleaned
                if len(device_overrides) >= 64:
                    break

    return {
        "enabled": bool(src.get("enabled", False)),
        "storage_dir": raw_dir,
        "max_mb": max_mb,
        "max_days": max_days,
        "max_files": max_files,
        "selection_mode": selection_mode,
        "devices": devices,
        "device_overrides": device_overrides,
        "poll_interval_s": poll_s,
        "save_thumbnail": bool(src.get("save_thumbnail", True)),
    }
def sanitize_did(did: str) -> str:
    """Sanitize a device ID into a safe single directory component."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(did or "").strip()).strip("._-")
    if not cleaned or cleaned in (".", ".."):
        return "unknown"
    return cleaned[:64]
def sanitize_file_id(file_id: str) -> str:
    """Sanitize a SmartCamera ``fileId`` into a safe filename suffix."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(file_id or "").strip()).strip("_-")
    return (cleaned or "clip")[:48]
def build_clip_stem(create_time_ms: int, file_id: str) -> str:
    """Build deterministic ``YYYYMMDD_HHMMSS_<fileId>`` clip filename stem."""
    sec = (int(create_time_ms) / 1000.0) if create_time_ms and create_time_ms > 0 else time.time()
    dt = datetime.fromtimestamp(sec).astimezone()
    return f"{dt:%Y%m%d_%H%M%S}_{sanitize_file_id(file_id)}"
def is_xiaomi_archive_candidate(
    did: str,
    info: Any,
    srcs: Iterable[Any] | None = None,
    spec: Any = None,
) -> bool:
    """Return True when *did* is a Xiaomi cloud-backed camera/doorbell/cateye device."""
    did_s = str(did or "").strip()
    if not did_s or did_s.startswith(_NON_CLOUD_PREFIXES):
        return False
    if srcs is not None:
        src_strs = {str(getattr(s, "value", s) or "").strip().lower() for s in srcs}
        if src_strs and not (src_strs & {"cloud_http", "cloud_mqtt"}):
            return False
    model = str(getattr(info, "model", "") or "").strip().lower()
    if any(tok in model for tok in _CAMERA_MODEL_TOKENS):
        return True
    services = getattr(spec, "services", None)
    svc_iter: Iterable[Any]
    if isinstance(services, Mapping):
        svc_iter = services.values()
    elif isinstance(services, Iterable) and not isinstance(services, (str, bytes)):
        svc_iter = services
    else:
        return False
    for svc in svc_iter:
        sname = str(getattr(svc, "name", "") or "").strip().lower()
        if sname in _CAMERA_SPEC_SERVICE_NAMES:
            return True
        urn_obj = getattr(svc, "urn", None)
        surn = str(getattr(urn_obj, "raw", urn_obj) or "").lower()
        stype = str(getattr(svc, "type", "") or "").lower()
        if any(tok in stype or tok in surn for tok in _CAMERA_SPEC_SERVICES):
            return True
    return False
def default_archive_dir(hass: Any) -> Path:
    """Return the default HA media directory path for archived clips."""
    cfg = getattr(hass, "config", None)
    media_dirs = getattr(cfg, "media_dirs", None)
    if isinstance(media_dirs, Mapping):
        local_dir = media_dirs.get("local")
        if local_dir:
            return Path(str(local_dir)) / "unihome_clips"
    path_fn = getattr(cfg, "path", None)
    if callable(path_fn):
        return Path(str(path_fn("media", "unihome_clips")))
    return Path("media/unihome_clips")
def _validate_archive_dir_sync(path: Path) -> None:
    if path.exists() and path.is_symlink():
        raise ValueError(f"invalid archive storage directory: symlink not allowed ({path})")
    try:
        path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir() or path.is_symlink():
            raise ValueError(f"invalid archive storage directory: {path}")
        probe = path / f".unihome_write_test_{os.getpid()}"
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as err:
        raise ValueError(f"archive storage directory not writable ({err})") from err
def resolve_archive_dir(hass: Any, raw_dir: str, *, validate_writable: bool = False) -> Path:
    """Resolve and safety-check the archive root directory (run in executor if *validate_writable*)."""
    cleaned = str(raw_dir or "").replace("\x00", "").strip()
    if not cleaned:
        cand = default_archive_dir(hass)
    else:
        cand = Path(cleaned).expanduser()
        if not cand.is_absolute():
            path_fn = getattr(getattr(hass, "config", None), "path", None)
            if callable(path_fn):
                cand = Path(str(path_fn(str(cand))))
    resolved = cand.resolve(strict=False)

    forbidden: set[Path] = set(_FORBIDDEN_EXACT_DIRS)
    with contextlib.suppress(Exception):
        forbidden.add(Path.home().resolve(strict=False))

    cfg = getattr(hass, "config", None)
    cfg_dir: Path | None = None
    if cfg is not None:
        raw_cd = getattr(cfg, "config_dir", None)
        if raw_cd:
            cfg_dir = Path(str(raw_cd)).resolve(strict=False)
        elif callable(getattr(cfg, "path", None)):
            cfg_dir = Path(str(cfg.path())).resolve(strict=False)

    if cfg_dir is not None:
        forbidden.add(cfg_dir)
        storage_dir = (cfg_dir / ".storage").resolve(strict=False)
        if resolved == storage_dir or resolved.is_relative_to(storage_dir):
            raise ValueError("invalid archive storage directory: cannot write inside .storage")

    if resolved in forbidden:
        raise ValueError(f"invalid archive storage directory: {resolved}")

    if validate_writable:
        _validate_archive_dir_sync(resolved)
    return resolved
def _storage_probe_sync(
    hass: Any,
    raw_dir: str,
    *,
    limit: int = 0,
    did_filter: str | None = None,
) -> dict[str, Any]:
    root = resolve_archive_dir(hass, raw_dir, validate_writable=False)
    default_dir = str(default_archive_dir(hass).resolve(strict=False))
    clips = _scan_clips_sync(root, read_sidecars=False, did_filter=did_filter)
    total_bytes = sum(int(c["size_bytes"]) for c in clips)
    clip_count = len(clips)

    hydrated_ids: set[int] = set()
    by_did: dict[str, dict[str, Any]] = {}
    for c in clips:
        sdid = str(c["did"])
        sz = int(c["size_bytes"])
        row = by_did.get(sdid)
        if row is None:
            _apply_sidecar_meta(c, Path(str(c["path"])).with_suffix(".json"))
            hydrated_ids.add(id(c))
            by_did[sdid] = {
                "did": sdid,
                "name": str(c.get("name") or sdid),
                "model": str(c.get("model") or ""),
                "clip_count": 1,
                "total_bytes": sz,
                "last_clip_time_ms": int(c.get("create_time_ms") or 0),
                "last_event_type": str(c.get("event_type") or ""),
                "last_filename": str(c.get("filename") or ""),
            }
        else:
            row["clip_count"] += 1
            row["total_bytes"] += sz

    filtered = clips
    if did_filter:
        sdid = sanitize_did(did_filter)
        filtered = [c for c in clips if c["did"] == sdid]
    if limit > 0:
        filtered = filtered[:limit]
        for c in filtered:
            if id(c) not in hydrated_ids:
                _apply_sidecar_meta(c, Path(str(c["path"])).with_suffix(".json"))
                hydrated_ids.add(id(c))
        if len(filtered) > 1:
            filtered.sort(key=lambda c: (int(c["create_time_ms"]), str(c["stem"])), reverse=True)

    disk_free = 0
    disk_total = 0
    probe_target = root
    while not probe_target.exists() and probe_target != probe_target.parent:
        probe_target = probe_target.parent
    if probe_target.exists():
        with contextlib.suppress(OSError):
            du = shutil.disk_usage(probe_target)
            disk_free = int(du.free)
            disk_total = int(du.total)

    return {
        "resolved_dir": str(root),
        "default_dir": default_dir,
        "clip_count": clip_count,
        "total_bytes": total_bytes,
        "disk_free_bytes": disk_free,
        "disk_total_bytes": disk_total,
        "by_did": by_did,
        "clips": filtered,
    }
def parse_hls_playlist(text: str, *, base_url: str = "") -> list[HlsSegment]:
    """Parse an HLS ``.m3u8`` playlist into ordered :class:`HlsSegment` entries."""
    segments: list[HlsSegment] = []
    media_seq = 0
    next_dur = 0.0
    key_method = "NONE"
    key_uri: str | None = None
    explicit_iv: bytes | None = None

    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            with contextlib.suppress(ValueError):
                media_seq = max(0, int(line.split(":", 1)[1].strip()))
            continue
        if line.startswith("#EXT-X-KEY:"):
            m_match = _EXT_KEY_METHOD_RE.search(line)
            key_method = m_match.group(1).upper() if m_match else "NONE"
            u_match = _EXT_KEY_URI_RE.search(line)
            raw_uri = u_match.group(1).strip() if u_match else ""
            if raw_uri and base_url and not raw_uri.startswith(("https://", "http://", "data:")):
                key_uri = urljoin(base_url, raw_uri)
            else:
                key_uri = raw_uri or None
            i_match = _EXT_KEY_IV_RE.search(line)
            if i_match:
                hex_iv = i_match.group(1).zfill(32)[-32:]
                with contextlib.suppress(ValueError):
                    explicit_iv = bytes.fromhex(hex_iv)
            else:
                explicit_iv = None
            continue
        if line.startswith("#EXTINF:"):
            dur_part = line[8:].split(",", 1)[0].strip()
            with contextlib.suppress(ValueError):
                parsed_dur = float(dur_part)
                next_dur = max(0.0, parsed_dur) if math.isfinite(parsed_dur) else 0.0
            continue
        if line.startswith("#"):
            continue
        if len(segments) >= _MAX_SEGMENTS_PER_CLIP:
            break
        seg_url = urljoin(base_url, line) if base_url and not line.startswith(("https://", "http://")) else line
        seq = media_seq + len(segments)
        iv = explicit_iv if explicit_iv is not None else seq.to_bytes(16, "big")
        segments.append(
            HlsSegment(
                url=seg_url,
                duration=next_dur,
                key_method=key_method,
                key_uri=key_uri if key_method != "NONE" else None,
                iv=iv,
                sequence=seq,
            )
        )
        next_dur = 0.0
    return segments
def decrypt_aes_cbc_pkcs7(enc: bytes, key: bytes, iv: bytes) -> bytes:
    """Decrypt AES-128-CBC ciphertext and remove valid PKCS#7 padding."""
    if len(key) != 16:
        raise ValueError(f"AES-128 key must be 16 bytes, got {len(key)}")
    if len(iv) != 16:
        raise ValueError(f"AES-128 IV must be 16 bytes, got {len(iv)}")
    if not enc or (len(enc) % 16) != 0:
        raise ValueError("AES-128-CBC ciphertext must be a non-empty multiple of 16 bytes")
    if _NATIVE_AES_CBC_LENIENT is not None:
        return _NATIVE_AES_CBC_LENIENT(enc, key, iv)
    if _NATIVE_AES_CBC_DECRYPT is not None:
        plain = _NATIVE_AES_CBC_DECRYPT(key, iv, enc, False)
    else:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        plain = dec.update(enc) + dec.finalize()
    pad = plain[-1]
    if 1 <= pad <= 16 and plain.endswith(bytes([pad]) * pad):
        plain = plain[:-pad]
    return plain
def _write_bytes_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".uh_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise
def _apply_sidecar_meta(
    clip: dict[str, Any],
    json_path: Path,
    json_bytes: int | None = None,
) -> dict[str, Any]:
    if json_bytes is None:
        try:
            st = json_path.lstat()
        except OSError:
            return clip
        if not stat.S_ISREG(st.st_mode):
            return clip
        json_bytes = int(st.st_size)
    if not (0 < json_bytes <= _MAX_SIDECAR_BYTES):
        return clip
    meta: dict[str, Any] = {}
    with contextlib.suppress(OSError, ValueError):
        parsed = jsonwire.loads(json_path.read_bytes())
        if isinstance(parsed, dict):
            meta = parsed
    if not meta:
        return clip
    sdid = str(clip["did"])
    stem = str(clip["stem"])
    with contextlib.suppress(TypeError, ValueError):
        c_ms = int(meta.get("create_time_ms") or 0)
        if c_ms > 0:
            clip["create_time_ms"] = c_ms
    with contextlib.suppress(TypeError, ValueError, OverflowError):
        raw_dur = float(meta.get("duration_s") or 0.0)
        clip["duration_s"] = round(max(0.0, raw_dur), 1) if math.isfinite(raw_dur) else 0.0
    clip["name"] = str(meta.get("name") or sdid)
    clip["model"] = str(meta.get("model") or "")
    clip["file_id"] = str(meta.get("file_id") or stem.split("_", 2)[-1])
    clip["event_type"] = str(meta.get("event_type") or "Event")
    clip["is_over"] = bool(meta.get("is_over", True))
    return clip
def _scan_clips_sync(
    root: Path,
    *,
    limit: int = 0,
    did_filter: str | None = None,
    read_sidecars: bool = True,
) -> list[dict[str, Any]]:
    if not root.is_dir() or root.is_symlink():
        return []
    did_dirs: list[tuple[str, Path]] = []
    if did_filter:
        sdid = sanitize_did(did_filter)
        if not SAFE_DID_RE.match(sdid):
            return []
        cand_dir = root / sdid
        try:
            dst = cand_dir.lstat()
        except OSError:
            return []
        if not stat.S_ISDIR(dst.st_mode):
            return []
        did_dirs.append((sdid, cand_dir))
    else:
        try:
            with os.scandir(root) as it:
                for d_entry in it:
                    if d_entry.name.startswith(".") or not SAFE_DID_RE.match(d_entry.name):
                        continue
                    try:
                        if not d_entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    did_dirs.append((d_entry.name, Path(d_entry.path)))
        except OSError:
            return []

    candidates: list[tuple[int, str, str, Path, int, int, int, Path]] = []
    for d_name, d_path in did_dirs:
        mp4_rows: list[tuple[str, Path, os.stat_result]] = []
        jpg_sizes: dict[str, int] = {}
        json_info: dict[str, tuple[int, Path]] = {}
        try:
            with os.scandir(d_path) as it:
                for f_entry in it:
                    name = f_entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if not f_entry.is_file(follow_symlinks=False):
                            continue
                        fst = f_entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if name.endswith(".mp4"):
                        if not CLIP_FILE_RE.match(name):
                            continue
                        stem = name[:-4]
                        if not CLIP_STEM_RE.match(stem):
                            continue
                        mp4_rows.append((stem, Path(f_entry.path), fst))
                    elif name.endswith(".jpg"):
                        stem = name[:-4]
                        if CLIP_STEM_RE.match(stem):
                            jpg_sizes[stem] = int(fst.st_size)
                    elif name.endswith(".json"):
                        stem = name[:-5]
                        if CLIP_STEM_RE.match(stem):
                            json_info[stem] = (int(fst.st_size), Path(f_entry.path))
        except OSError:
            continue

        for stem, mp4_path, mp4_stat in mp4_rows:
            try:
                sort_ts_ms = int(datetime.strptime(stem[:15], "%Y%m%d_%H%M%S").timestamp() * 1000)
            except ValueError:
                sort_ts_ms = int(mp4_stat.st_mtime_ns // 1_000_000)
            mp4_bytes = int(mp4_stat.st_size)
            jpg_bytes = jpg_sizes.get(stem, -1)
            json_bytes, json_path = json_info.get(stem, (0, d_path / f"{stem}.json"))
            candidates.append((sort_ts_ms, stem, d_name, mp4_path, mp4_bytes, jpg_bytes, json_bytes, json_path))

    candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
    if limit > 0:
        candidates = candidates[:limit]

    clips: list[dict[str, Any]] = []
    for sort_ts_ms, stem, d_name, mp4_path, mp4_bytes, jpg_bytes, json_bytes, json_path in candidates:
        has_thumb = jpg_bytes >= 0
        total_bytes = mp4_bytes + max(0, jpg_bytes) + max(0, json_bytes)
        clip: dict[str, Any] = {
            "did": d_name,
            "filename": mp4_path.name,
            "stem": stem,
            "name": d_name,
            "model": "",
            "file_id": stem.split("_", 2)[-1],
            "event_type": "Event",
            "create_time_ms": sort_ts_ms,
            "duration_s": 0.0,
            "is_over": True,
            "mp4_bytes": mp4_bytes,
            "size_bytes": total_bytes,
            "has_thumb": has_thumb,
            "path": str(mp4_path),
            "media_content_id": f"media-source://{DOMAIN}/clips/{d_name}/{mp4_path.name}",
        }
        if read_sidecars and 0 < json_bytes <= _MAX_SIDECAR_BYTES:
            _apply_sidecar_meta(clip, json_path, json_bytes)
        clips.append(clip)

    if limit == 0 or len(clips) > 1:
        clips.sort(key=lambda c: (int(c["create_time_ms"]), str(c["stem"])), reverse=True)
    return clips
def _unlink_clip_group_sync(root: Path, did: str, stem: str) -> dict[str, Any]:
    d_dir = root / did
    mp4_path = d_dir / f"{stem}.mp4"
    jpg_path = d_dir / f"{stem}.jpg"
    json_path = d_dir / f"{stem}.json"

    sizes: dict[Path, tuple[bool, int]] = {}
    for p in (mp4_path, jpg_path, json_path):
        try:
            st = p.lstat()
        except FileNotFoundError:
            sizes[p] = (False, 0)
        except OSError as err:
            if p == mp4_path:
                _LOG.warning("failed to stat clip mp4 %s: %s", p, err)
                return {"mp4_deleted": False, "freed_bytes": 0, "errors": [str(err)]}
            _LOG.warning("failed to stat clip sidecar %s: %s", p, err)
            sizes[p] = (False, 0)
        else:
            if stat.S_ISREG(st.st_mode):
                sizes[p] = (True, int(st.st_size))
            else:
                if p == mp4_path:
                    return {"mp4_deleted": False, "freed_bytes": 0, "errors": ["not a regular file"]}
                sizes[p] = (False, 0)

    freed_bytes = 0
    errors: list[str] = []
    mp4_exists, mp4_sz = sizes[mp4_path]
    if mp4_exists:
        try:
            mp4_path.unlink()
            freed_bytes += mp4_sz
        except FileNotFoundError:
            pass
        except OSError as err:
            _LOG.warning("failed to unlink clip mp4 %s: %s", mp4_path, err)
            return {"mp4_deleted": False, "freed_bytes": 0, "errors": [str(err)]}

    for side_path in (jpg_path, json_path):
        side_exists, side_sz = sizes[side_path]
        if not side_exists:
            continue
        try:
            side_path.unlink()
            freed_bytes += side_sz
        except FileNotFoundError:
            pass
        except OSError as err:
            _LOG.warning("failed to unlink clip sidecar %s: %s", side_path, err)
            errors.append(str(err))

    if d_dir.is_dir() and not d_dir.is_symlink():
        with contextlib.suppress(OSError):
            if not any(d_dir.iterdir()):
                d_dir.rmdir()
    return {"mp4_deleted": True, "freed_bytes": freed_bytes, "errors": errors}


def _read_disk_clip_state_sync(
    root: Path, sdid: str, create_ms: int, fid: str
) -> tuple[float, bool] | None:
    """Read ``(duration_s, is_over)`` for an on-disk clip pair if present and valid."""
    if create_ms <= 0 or not fid or not SAFE_DID_RE.match(sdid):
        return None
    stem = build_clip_stem(create_ms, fid)
    dev_dir = root / sdid
    mp4_path = dev_dir / f"{stem}.mp4"
    json_path = dev_dir / f"{stem}.json"
    tmp_path = dev_dir / f"{stem}.mp4.tmp"
    if not (
        mp4_path.is_file()
        and not mp4_path.is_symlink()
        and json_path.is_file()
        and not json_path.is_symlink()
        and not tmp_path.exists()
    ):
        return None
    try:
        meta = jsonwire.loads(json_path.read_bytes())
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(meta, dict) or str(meta.get("file_id") or "") != fid:
        return None
    return (_safe_duration_s(meta.get("duration_s")), bool(meta.get("is_over", True)))


def _safe_duration_s(raw: Any) -> float:
    if raw is None or isinstance(raw, bool):
        return 0.0
    try:
        val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return val if math.isfinite(val) and val >= 0.0 else 0.0


def _clip_present_on_disk_sync(
    root: Path, sdid: str, create_ms: int, fid: str
) -> bool:
    """Return True if a completed ``.mp4`` and ``.json`` pair already exists on disk."""
    st = _read_disk_clip_state_sync(root, sdid, create_ms, fid)
    return bool(st is not None and st[1])


def prune_archive_sync(
    root: Path,
    *,
    max_mb: int,
    max_days: int,
    max_files: int,
    device_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    affected_out: dict[str, dict[str, Any] | None] | None = None,
) -> dict[str, int]:
    """Enforce per-device overrides and global retention caps oldest-first."""
    clips = _scan_clips_sync(root)
    if not clips:
        return {"deleted": 0, "freed_bytes": 0, "clip_count": 0, "total_bytes": 0, "failed": 0}

    ov_by_sdid: dict[str, dict[str, int]] = {}
    if isinstance(device_overrides, Mapping):
        for raw_did, raw_ov in device_overrides.items():
            if not isinstance(raw_ov, Mapping):
                continue
            sdid = sanitize_did(str(raw_did or ""))
            parsed_ov: dict[str, int] = {}
            for k in ("max_mb", "max_days", "max_files"):
                raw_val = raw_ov.get(k)
                if raw_val is not None and not isinstance(raw_val, bool):
                    with contextlib.suppress(TypeError, ValueError, OverflowError):
                        parsed_ov[k] = int(raw_val)
            if parsed_ov:
                ov_by_sdid[sdid] = parsed_ov

    active: list[dict[str, Any] | None] = [dict(c) for c in reversed(clips)]
    total_bytes = sum(int(c["size_bytes"]) for c in active if c is not None)
    remaining = len(active)
    dev_counts: dict[str, int] = {}
    dev_bytes: dict[str, int] = {}
    for c in active:
        if c is None:
            continue
        sd = str(c["did"])
        dev_counts[sd] = dev_counts.get(sd, 0) + 1
        dev_bytes[sd] = dev_bytes.get(sd, 0) + int(c["size_bytes"])

    deleted = 0
    freed = 0
    failed = 0
    failed_dev_cap: set[str] = set()
    dropped_sdids: set[str] = set()
    now_ms = int(time.time() * 1000)
    max_bytes = int(max_mb) * 1024 * 1024 if max_mb > 0 else 0

    def _drop_idx(idx: int) -> bool:
        nonlocal total_bytes, remaining, deleted, freed, failed
        clip = active[idx]
        if clip is None:
            return False
        sd = str(clip["did"])
        res = _unlink_clip_group_sync(root, sd, str(clip["stem"]))
        if not res["mp4_deleted"]:
            failed += 1
            return False
        freed_actual = int(res["freed_bytes"])
        total_bytes = max(0, total_bytes - freed_actual)
        dev_bytes[sd] = max(0, dev_bytes.get(sd, 0) - freed_actual)
        dev_counts[sd] = max(0, dev_counts.get(sd, 0) - 1)
        dropped_sdids.add(sd)
        remaining -= 1
        deleted += 1
        freed += freed_actual
        active[idx] = None
        return True

    # Pass 1: age check (per-device max_days override if present, else global max_days)
    # and per-device count/size caps.
    for idx, clip in enumerate(active):
        if clip is None:
            continue
        sd = str(clip["did"])
        ov = ov_by_sdid.get(sd, {})
        eff_days = ov["max_days"] if "max_days" in ov else int(max_days)
        cutoff_ms = now_ms - eff_days * 86_400_000 if eff_days > 0 else 0
        ov_files = ov.get("max_files", 0)
        ov_bytes = ov["max_mb"] * 1024 * 1024 if ov.get("max_mb", 0) > 0 else 0
        drop = False
        if cutoff_ms > 0 and int(clip["create_time_ms"]) < cutoff_ms:
            drop = True
        elif sd not in failed_dev_cap:
            if ov_files > 0 and dev_counts.get(sd, 0) > ov_files:
                drop = True
            elif ov_bytes > 0 and dev_bytes.get(sd, 0) > ov_bytes and (
                dev_counts.get(sd, 0) > 1 or int(clip["size_bytes"]) > ov_bytes
            ):
                drop = True
        if drop:
            if not _drop_idx(idx):
                failed_dev_cap.add(sd)

    # Pass 2: global file count & total capacity caps oldest-first.
    for idx, clip in enumerate(active):
        if clip is None:
            continue
        drop = False
        if max_files > 0 and remaining > max_files:
            drop = True
        elif max_bytes > 0 and total_bytes > max_bytes and (
            remaining > 1 or int(clip["size_bytes"]) > max_bytes
        ):
            drop = True
        if drop:
            if not _drop_idx(idx):
                break

    if affected_out is not None and dropped_sdids:
        for sd in dropped_sdids:
            affected_out[sd] = None
        for c in reversed(active):
            if c is None:
                continue
            sd = str(c["did"])
            if sd in dropped_sdids and affected_out[sd] is None:
                affected_out[sd] = {
                    "create_time_ms": c.get("create_time_ms") or 0,
                    "event_type": c.get("event_type") or "Event",
                    "media_content_id": c.get("media_content_id") or "",
                    "duration_s": c.get("duration_s") or 0.0,
                }

    return {
        "deleted": deleted,
        "freed_bytes": freed,
        "clip_count": remaining,
        "total_bytes": total_bytes,
        "failed": failed,
    }


def delete_clip_sync(root: Path, did: str, filename: str) -> bool:
    """Safely delete one archived ``.mp4`` clip and its paired thumbnail/sidecar."""
    if not SAFE_DID_RE.match(did) or not CLIP_FILE_RE.match(filename) or not filename.endswith(".mp4"):
        raise ValueError("invalid clip identifier")
    root_res = root.resolve(strict=False)
    mp4_path = (root_res / did / filename).resolve(strict=False)
    if not mp4_path.is_relative_to(root_res) or mp4_path.is_symlink():
        raise ValueError("invalid clip path")
    if not mp4_path.is_file():
        return False
    res = _unlink_clip_group_sync(root_res, did, mp4_path.stem)
    return bool(res["mp4_deleted"])


def _delete_clip_with_meta_sync(
    root: Path, did: str, filename: str
) -> tuple[bool, str, dict[str, Any] | None]:
    """Delete one clip and return ``(deleted, file_id, newest_remaining_for_did)``."""
    if not SAFE_DID_RE.match(did) or not CLIP_FILE_RE.match(filename) or not filename.endswith(".mp4"):
        raise ValueError("invalid clip identifier")
    root_res = root.resolve(strict=False)
    mp4_path = (root_res / did / filename).resolve(strict=False)
    if not mp4_path.is_relative_to(root_res) or mp4_path.is_symlink():
        raise ValueError("invalid clip path")
    if not mp4_path.is_file():
        return False, "", None

    stem = mp4_path.stem
    fid = stem.split("_", 2)[-1]
    json_path = mp4_path.with_suffix(".json")
    if json_path.is_file() and not json_path.is_symlink():
        with contextlib.suppress(OSError, ValueError):
            if json_path.stat().st_size <= _MAX_SIDECAR_BYTES:
                meta = jsonwire.loads(json_path.read_bytes())
                if isinstance(meta, dict) and meta.get("file_id"):
                    fid = str(meta["file_id"])

    res = _unlink_clip_group_sync(root_res, did, stem)
    if not res["mp4_deleted"]:
        return False, "", None

    remaining = _scan_clips_sync(root_res, limit=1, did_filter=did)
    newest: dict[str, Any] | None = None
    if remaining:
        c = remaining[0]
        newest = {
            "create_time_ms": c["create_time_ms"],
            "event_type": c["event_type"],
            "media_content_id": c["media_content_id"],
            "duration_s": c["duration_s"],
        }
    return True, fid, newest


def resolve_clip_file_sync(root: Path, did: str, filename: str) -> tuple[Path, str] | None:
    """Validate and resolve a single ``.mp4`` or ``.jpg`` clip file for serving."""
    if not SAFE_DID_RE.match(did) or not CLIP_FILE_RE.match(filename):
        raise ValueError("invalid clip path")
    root_res = root.resolve(strict=False)
    cand = root_res / did / filename
    if cand.is_symlink():
        return None
    resolved = cand.resolve(strict=False)
    if not resolved.is_relative_to(root_res) or not resolved.is_file():
        return None
    mime = "video/mp4" if filename.endswith(".mp4") else "image/jpeg"
    return resolved, mime


def _cleanup_stale_tmp_sync(root: Path, *, max_age_s: float = 3600.0) -> None:
    tmp_root = root / ".tmp"
    if not tmp_root.is_dir() or tmp_root.is_symlink():
        return
    cutoff = time.time() - max_age_s
    with contextlib.suppress(OSError):
        for entry in tmp_root.iterdir():
            if not entry.name.startswith("uh_clip_"):
                continue
            with contextlib.suppress(OSError):
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)


def _write_segment_file_sync(seg_path: Path, data: bytes) -> None:
    seg_path.write_bytes(data)


def _replace_clip_outputs_sync(
    out_mp4: Path,
    dst_mp4: Path,
    thumb_bytes: bytes | None,
    dst_thumb: Path,
    sidecar: Mapping[str, Any],
    dst_json: Path,
) -> int:
    dst_mp4.parent.mkdir(parents=True, exist_ok=True)
    wrote_thumb = False
    wrote_json = False
    total = 0
    try:
        if thumb_bytes:
            _write_bytes_atomic(dst_thumb, thumb_bytes)
            wrote_thumb = True
            total += len(thumb_bytes)
        side_bytes = jsonwire.dumps_bytes(sidecar, ensure_ascii=False)
        _write_bytes_atomic(dst_json, side_bytes)
        wrote_json = True
        total += len(side_bytes)
        os.replace(out_mp4, dst_mp4)
    except BaseException:
        if wrote_json:
            with contextlib.suppress(OSError):
                dst_json.unlink()
        if wrote_thumb:
            with contextlib.suppress(OSError):
                dst_thumb.unlink()
        raise
    total += int(dst_mp4.stat().st_size)
    return total


def _active_archive_from_hass(hass: Any) -> VideoClipArchive | None:
    cfg_entries = getattr(hass, "config_entries", None)
    loaded_fn = getattr(cfg_entries, "async_loaded_entries", None)
    if not callable(loaded_fn):
        return None
    loaded_entries = loaded_fn(DOMAIN)
    if not isinstance(loaded_entries, Iterable):
        return None
    for entry in loaded_entries:
        rt = getattr(entry, "runtime_data", None)
        vid = getattr(rt, "attached_video", None) if rt is not None else None
        arc = getattr(vid, "archive", None) if vid is not None else None
        if arc is not None:
            return arc
    return None


def ensure_clip_view_registered(hass: Any) -> None:
    """Register :class:`UniHomeVideoClipView` on ``hass.http`` once."""
    http_obj = getattr(hass, "http", None)
    reg_fn = getattr(http_obj, "register_view", None)
    if hass is None or not callable(reg_fn):
        return
    data_map = getattr(hass, "data", None)
    if isinstance(data_map, dict):
        bucket = data_map.setdefault(DOMAIN, {})
        if isinstance(bucket, dict) and bucket.get("clip_view_registered"):
            return
    try:
        from homeassistant.components.http import HomeAssistantView
    except ImportError:
        return
    try:
        from homeassistant.helpers.http import KEY_AUTHENTICATED
    except ImportError:
        KEY_AUTHENTICATED = "ha_authenticated"

    class UniHomeVideoClipView(HomeAssistantView):
        """Serve locally archived clip ``.mp4`` and ``.jpg`` files with HA auth."""

        url = f"{CLIP_VIEW_URL_PREFIX}/{{did}}/{{filename}}"
        name = "api:unihome:video:clip"
        requires_auth = False

        def _check_auth(self, request: web.Request) -> None:
            if request.get(KEY_AUTHENTICATED, False):
                return
            if hdrs.AUTHORIZATION in request.headers:
                # Real Bearer auth attempt: return 401 so ban middleware counts it.
                raise web.HTTPUnauthorized
            # No Authorization header: likely an expired ?authSig= from an open browser tab.
            # Return 403 so access is still denied without triggering HA IP bans.
            raise web.HTTPForbidden

        async def _resolve(
            self, request: web.Request, did: str, filename: str
        ) -> tuple[Path, str]:
            self._check_auth(request)
            hass_inst = getattr(request, "app", {}).get("hass") or hass
            arc = _active_archive_from_hass(hass_inst)
            if arc is None:
                raise web.HTTPNotFound
            try:
                hit = await arc.async_resolve_clip_file(did, filename)
            except ValueError as err:
                raise web.HTTPBadRequest from err
            if hit is None:
                raise web.HTTPNotFound
            return hit

        async def head(self, request: web.Request, did: str, filename: str) -> web.Response:
            _path, mime = await self._resolve(request, did, filename)
            return web.Response(
                content_type=mime,
                headers={"Cache-Control": "private, max-age=3600"},
            )

        async def get(self, request: web.Request, did: str, filename: str) -> web.FileResponse:
            path, mime = await self._resolve(request, did, filename)
            return web.FileResponse(
                path,
                headers={
                    "Content-Type": mime,
                    "Cache-Control": "private, max-age=3600",
                },
            )

    reg_fn(UniHomeVideoClipView())
    if isinstance(data_map, dict) and isinstance(data_map.get(DOMAIN), dict):
        data_map[DOMAIN]["clip_view_registered"] = True


def _sign_clip_url(hass: Any, raw_path: str) -> str:
    if hass is not None and getattr(hass, "http", None) is not None:
        with contextlib.suppress(Exception):
            from homeassistant.components.http.auth import async_sign_path

            return str(async_sign_path(hass, raw_path, timedelta(hours=1)))
    return raw_path


class _ClipDeletedError(Exception):
    """Sentinel raised when a clip is deleted while being downloaded or saved."""


class VideoClipArchive:
    """Manages Xiaomi cloud event clip downloading, AES decryption, concat, and retention."""
    def __init__(self, hass: Any, manager: Any, runtime: Any) -> None:
        self.hass = hass
        self.manager = manager
        self.runtime = runtime
        self._lock = asyncio.Lock()
        self._io_lock = asyncio.Lock()
        self._poll_handle: asyncio.TimerHandle | None = None
        self._init_handle: asyncio.TimerHandle | None = None
        self._event_handles: dict[str, asyncio.TimerHandle] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._active_procs: set[asyncio.subprocess.Process] = set()
        self._seen: dict[tuple[str, str], tuple[float, bool]] = {}
        self._deleted_fids: dict[tuple[str, str], None] = {}
        self._pending_sync_dids: set[str] = set()
        self._pending_sync_all: bool = False
        self._seen_loaded = False
        self._last_dir_key: str | None = None
        self._dir_gen: int = 0
        self._last_clip_by_did: dict[str, dict[str, Any]] = {}
        self._last_sync_at: float | None = None
        self._last_error: str = ""
        self._stopped = False

    def config(self) -> dict[str, Any]:
        """Return normalized archive sub-options from ``VideoManager``."""
        return dict(self.manager.config().get("archive") or DEFAULT_ARCHIVE_OPTIONS)
    def _spawn(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task
    def _cancel_timers(self) -> None:
        for attr in ("_init_handle", "_poll_handle"):
            h = getattr(self, attr)
            if h is not None:
                h.cancel()
                setattr(self, attr, None)
        for h in self._event_handles.values():
            h.cancel()
        self._event_handles.clear()
        self._pending_sync_dids.clear()
        self._pending_sync_all = False
    def _arm_poll_timer(self, interval_s: int) -> None:
        if self._poll_handle is not None:
            self._poll_handle.cancel()
            self._poll_handle = None
        if interval_s <= 0 or self._stopped or self.hass is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def _on_poll() -> None:
            self._poll_handle = None
            if self._stopped:
                return
            self._spawn(self._async_bg_sync(did=None), name="unihome_video_archive_poll")
            self._arm_poll_timer(int(self.config().get("poll_interval_s") or 0))

        self._poll_handle = loop.call_later(float(interval_s), _on_poll)
    def _sync_dir_key(self, cur_dir: str) -> None:
        if self._last_dir_key is None:
            self._last_dir_key = cur_dir
        elif self._last_dir_key != cur_dir:
            self._seen.clear()
            self._deleted_fids.clear()
            self._last_clip_by_did.clear()
            self._seen_loaded = False
            self._dir_gen += 1
            self._last_dir_key = cur_dir
    def start(self) -> None:
        """Arm periodic/initial event clip backfill when enabled."""
        self._stopped = False
        cfg = self.config()
        self._sync_dir_key(str(cfg.get("storage_dir") or ""))
        if not cfg["enabled"]:
            return
        ensure_clip_view_registered(self.hass)
        if self.hass is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._init_handle is None:
            def _kick() -> None:
                self._init_handle = None
                if not self._stopped and self.config()["enabled"]:
                    self._spawn(self._async_initial_sync(), name="unihome_video_archive_init")

            self._init_handle = loop.call_later(_INITIAL_SYNC_DELAY_S, _kick)
        self._arm_poll_timer(int(cfg["poll_interval_s"]))
    def apply_options(self) -> None:
        """Re-apply changed archive settings cleanly without duplicating timers."""
        self._cancel_timers()
        cfg = self.config()
        self._sync_dir_key(str(cfg.get("storage_dir") or ""))
        if cfg["enabled"] and not self._stopped:
            self.start()
    async def async_stop(self) -> None:
        """Cancel timers and active tasks cleanly on unload/shutdown."""
        self._stopped = True
        self._cancel_timers()
        for proc in list(self._active_procs):
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
        tasks = list(self._tasks)
        for t in tasks:
            if not t.done():
                t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._active_procs.clear()
    def _eligible_entries(self) -> list[tuple[str, str, str]]:
        hub = getattr(self.runtime, "hub", None)
        devices = getattr(hub, "devices", None) if hub is not None else None
        if not isinstance(devices, Mapping):
            return []
        excluded = getattr(self.runtime, "excluded", ()) or ()
        src_fn = getattr(hub, "sources", None)
        spec_fn = getattr(hub, "spec_for", None)
        out: list[tuple[str, str, str]] = []
        for did, info in devices.items():
            did_s = str(did or "").strip()
            if not did_s or did_s in excluded:
                continue
            srcs = src_fn(did_s) if callable(src_fn) else None
            spec = spec_fn(did_s) if callable(spec_fn) else None
            if is_xiaomi_archive_candidate(did_s, info, srcs, spec):
                name = str(getattr(info, "name", "") or did_s)
                model = str(getattr(info, "model", "") or "")
                out.append((did_s, name, model))
        out.sort(key=lambda r: (r[1].lower(), r[0]))
        return out
    def eligible_devices(self) -> list[dict[str, str]]:
        """Return candidate Xiaomi camera/doorbell/cateye devices for UI selection."""
        return [
            {
                "did": did,
                "sanitized_did": sanitize_did(did),
                "name": name,
                "model": model,
                "entity_id": self._find_camera_entity_id(did),
            }
            for did, name, model in self._eligible_entries()
        ]
    def _target_entries(self, only_did: str | None = None) -> list[tuple[str, str, str]]:
        cfg = self.config()
        eligible = {did: (did, name, model) for did, name, model in self._eligible_entries()}
        selected = cfg.get("devices") or []
        mode = str(cfg.get("selection_mode") or ("selected" if selected else "all")).strip().lower()
        if only_did:
            hit = eligible.get(only_did)
            if hit is not None:
                return [hit]
            hub = getattr(self.runtime, "hub", None)
            info = getattr(hub, "devices", {}).get(only_did) if hub is not None else None
            if info is not None:
                src_fn = getattr(hub, "sources", None)
                spec_fn = getattr(hub, "spec_for", None)
                srcs_raw = src_fn(only_did) if callable(src_fn) else None
                srcs = srcs_raw if isinstance(srcs_raw, Iterable) else None
                spec = spec_fn(only_did) if callable(spec_fn) else None
                if is_xiaomi_archive_candidate(only_did, info, srcs, spec):
                    return [(only_did, str(getattr(info, "name", "") or only_did), str(getattr(info, "model", "") or ""))]
            return []
        if mode == "selected":
            return [eligible[d] for d in selected if d in eligible]
        return list(eligible.values())
    def _schedule_debounced_sync(self, did: str, delay_s: float) -> None:
        if self._stopped or self.hass is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        prev = self._event_handles.pop(did, None)
        if prev is not None:
            prev.cancel()

        def _fire() -> None:
            self._event_handles.pop(did, None)
            if self._stopped or not self.config()["enabled"]:
                return
            self._spawn(self._async_bg_sync(did=did), name=f"unihome_video_archive_ev:{did}")

        self._event_handles[did] = loop.call_later(delay_s, _fire)
    def note_device_event(self, did: str) -> None:
        """Schedule a debounced event-clip download when a camera/doorbell event arrives."""
        if self._stopped or not did:
            return
        cfg = self.config()
        if not cfg["enabled"]:
            return
        targets = {d for d, _n, _m in self._target_entries()}
        if did not in targets:
            return
        self._schedule_debounced_sync(did, _EVENT_DEBOUNCE_S)
    async def _async_initial_sync(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            root = await run_blocking(self.hass, resolve_archive_dir, self.hass, self.config()["storage_dir"])
            await run_blocking(self.hass, _cleanup_stale_tmp_sync, root)
            await self._ensure_seen_loaded(root)
            for did in list(self._last_clip_by_did):
                self._notify_camera_state(did)
        await self._async_bg_sync(did=None)
    def _record_seen(self, sdid: str, fid: str, dur_s: float, is_over: bool) -> None:
        key = (sdid, fid)
        self._seen.pop(key, None)
        self._seen[key] = (dur_s, is_over)
        while len(self._seen) > _MAX_SEEN_CLIPS:
            self._seen.pop(next(iter(self._seen)))
    def _set_last_clip_for_did(self, did: str, newest: dict[str, Any] | None) -> None:
        sdid = sanitize_did(did)
        keys = [did, sdid]
        for e_did, _n, _m in self._eligible_entries():
            if sanitize_did(e_did) == sdid and e_did not in keys:
                keys.append(e_did)
        for k in keys:
            if newest is not None:
                self._last_clip_by_did[k] = newest
            else:
                self._last_clip_by_did.pop(k, None)
        self._notify_camera_state(did)
    def _schedule_followup_sync(self, delay_s: float = 0.05) -> None:
        if self._stopped or self.hass is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if _FOLLOWUP_HANDLE_KEY in self._event_handles and delay_s > 0.0:
            return
        prev = self._event_handles.pop(_FOLLOWUP_HANDLE_KEY, None)
        if prev is not None:
            prev.cancel()

        def _fire() -> None:
            self._event_handles.pop(_FOLLOWUP_HANDLE_KEY, None)
            if self._stopped or not self.config()["enabled"]:
                self._pending_sync_dids.clear()
                self._pending_sync_all = False
                return
            if self._lock.locked():
                self._schedule_followup_sync(delay_s=0.5)
                return
            self._spawn(self._async_drain_pending_sync(), name="unihome_video_archive_followup")

        self._event_handles[_FOLLOWUP_HANDLE_KEY] = loop.call_later(max(0.0, delay_s), _fire)
    async def _async_drain_pending_sync(self) -> None:
        if self._stopped or self._lock.locked():
            return
        run_all = self._pending_sync_all
        dids = sorted(self._pending_sync_dids)
        self._pending_sync_all = False
        self._pending_sync_dids.clear()
        if run_all or len(dids) > 1:
            await self._async_bg_sync(did=None)
        elif dids:
            await self._async_bg_sync(did=dids[0])
    async def _async_bg_sync(self, *, did: str | None) -> None:
        if self._lock.locked():
            if did is None:
                self._pending_sync_all = True
                self._pending_sync_dids.clear()
            elif not self._pending_sync_all:
                self._pending_sync_dids.add(did)
            self._schedule_followup_sync(delay_s=0.05)
            return
        try:
            await self.async_sync(did=did, skip_if_busy=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
    async def _ensure_seen_loaded(self, root: Path) -> None:
        if self._seen_loaded:
            return
        existing = await run_blocking(self.hass, _scan_clips_sync, root)
        eligible_by_sdid = {sanitize_did(did): did for did, _n, _m in self._eligible_entries()}
        for c in existing:
            sdid = sanitize_did(str(c.get("did") or ""))
            if sdid:
                summary = {
                    "create_time_ms": c.get("create_time_ms") or 0,
                    "event_type": c.get("event_type") or "Event",
                    "media_content_id": c.get("media_content_id") or "",
                    "duration_s": c.get("duration_s") or 0.0,
                }
                self._last_clip_by_did.setdefault(sdid, summary)
                raw_did = eligible_by_sdid.get(sdid)
                if raw_did and raw_did != sdid:
                    self._last_clip_by_did.setdefault(raw_did, summary)
        for c in reversed(existing[:_MAX_SEEN_CLIPS]):
            fid = str(c.get("file_id") or "")
            if fid:
                sdid = sanitize_did(str(c.get("did") or ""))
                self._record_seen(
                    sdid,
                    fid,
                    float(c.get("duration_s") or 0.0),
                    bool(c.get("is_over", True)),
                )
        self._seen_loaded = True
    async def _resolve_key_bytes(
        self,
        sess: Any,
        key_uri: str,
        endpoints: CloudEndpoints,
        cache: dict[str, bytes],
    ) -> bytes:
        cached = cache.get(key_uri)
        if cached is not None:
            return cached
        if key_uri.startswith("data:"):
            head, _, b64_part = key_uri.partition(",")
            if ";base64" not in head.lower() or not b64_part:
                raise ValueError("unsupported HLS key data URI")
            kb = base64.b64decode(b64_part)
        else:
            if not _is_allowed_xiaomi_url(key_uri, endpoints):
                raise ValueError("disallowed HLS key host")
            async with sess.get(
                key_uri,
                allow_redirects=False,
                timeout=ClientTimeout(total=10),
            ) as resp:
                if resp.status != 200:
                    raise ValueError(f"HLS key HTTP {resp.status}")
                kb = await read_bounded_response(resp, _MAX_KEY_BYTES)
        if kb is None:
            raise ValueError("empty or unreadable HLS key response")
        if len(kb) != 16:
            raise ValueError(f"unexpected HLS AES key length {len(kb)}")
        cache[key_uri] = kb
        return kb
    async def _concat_with_ffmpeg(
        self,
        ffmpeg_bin: str,
        work_dir: Path,
        part_paths: list[Path],
        out_mp4: Path,
        *,
        is_ts: bool,
    ) -> None:
        list_file = work_dir / "concat.txt"
        await run_blocking(
            self.hass,
            list_file.write_text,
            "\n".join(f"file '{p.name}'" for p in part_paths) + "\n",
            "utf-8",
        )

        async def _run(use_adtstoasc: bool) -> tuple[int, str]:
            cmd = [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_file),
                "-c",
                "copy",
            ]
            if use_adtstoasc:
                cmd.extend(["-bsf:a", "aac_adtstoasc"])
            cmd.extend(["-movflags", "+faststart", str(out_mp4)])
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self._active_procs.add(proc)
            try:
                async with asyncio.timeout(_FFMPEG_TIMEOUT_S):
                    _out, err = await proc.communicate()
                return int(proc.returncode or 0), err.decode("utf-8", errors="replace").strip()
            except BaseException:
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
                with contextlib.suppress(BaseException):
                    await proc.wait()
                raise
            finally:
                self._active_procs.discard(proc)

        rc, stderr = await _run(is_ts)
        if rc != 0 and is_ts:
            rc, stderr = await _run(False)
        if rc != 0 or not await run_blocking(self.hass, out_mp4.is_file):
            raise RuntimeError(f"ffmpeg concat failed (rc={rc}): {scrub_media_url(stderr)[:160]}")
    async def _download_and_save_clip(
        self,
        *,
        root: Path,
        ev: Mapping[str, Any],
        name: str,
        endpoints: CloudEndpoints,
        ffmpeg_bin: str | None,
        max_clip_bytes: int,
        save_thumb: bool,
        sess: Any,
    ) -> dict[str, Any]:
        did = str(ev["did"])
        model = str(ev["model"])
        file_id = str(ev["file_id"])
        is_alarm = bool(ev.get("is_alarm", True))
        create_ms = int(ev.get("create_time_ms") or 0)
        dur_s = _safe_duration_s(ev.get("duration_s"))
        event_type = str(ev.get("event_type") or "Event")

        m3u8_text: str | None = None
        for codec in ("H264", "H265"):
            m3u8_text = await self.manager.xiaomi.async_fetch_cloud_event_m3u8(
                did, model, file_id, is_alarm=is_alarm, video_codec=codec
            )
            if m3u8_text:
                break
        if not m3u8_text:
            raise RuntimeError("empty SmartCamera m3u8 playlist")

        segs = parse_hls_playlist(m3u8_text, base_url=endpoints.smartcamera_api_base)
        if not segs:
            raise RuntimeError("SmartCamera m3u8 contained zero segments")

        tmp_root = root / ".tmp"
        await run_blocking(self.hass, lambda: tmp_root.mkdir(parents=True, exist_ok=True))
        work_dir = Path(
            await run_blocking(
                self.hass,
                tempfile.mkdtemp,
                prefix="uh_clip_",
                dir=str(tmp_root),
            )
        )

        key_cache: dict[str, bytes] = {}
        part_paths: list[Path] = []
        ts_segments_mem: list[bytes] = []
        total_dl = 0
        is_ts = False
        stream_remuxer = (
            _NATIVE_HLS_REMUXER_CLS(str(work_dir), True)
            if _NATIVE_HLS_REMUXER_CLS is not None
            else None
        )
        try:
            for idx, seg in enumerate(segs):
                if not _is_allowed_xiaomi_url(seg.url, endpoints):
                    raise ValueError("disallowed HLS segment host")
                async with sess.get(
                    seg.url,
                    allow_redirects=False,
                    timeout=ClientTimeout(total=20),
                ) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"segment {idx} HTTP {resp.status}")
                    raw_seg = await read_bounded_response(resp, _MAX_SEGMENT_BYTES)
                if raw_seg is None:
                    raise RuntimeError(f"segment {idx} unreadable")
                if len(raw_seg) > _MAX_SEGMENT_BYTES:
                    raise ValueError(f"segment {idx} exceeded max segment size")
                if not raw_seg:
                    raise ValueError(f"segment {idx} is empty")
                total_dl += len(raw_seg)
                if total_dl > max_clip_bytes:
                    raise ValueError("clip exceeded archive capacity bound")
                if stream_remuxer is not None:
                    if seg.key_method == "AES-128" and seg.key_uri:
                        key_bytes = await self._resolve_key_bytes(sess, seg.key_uri, endpoints, key_cache)
                        iv_bytes: bytes | None = seg.iv
                    elif seg.key_method == "NONE":
                        key_bytes = None
                        iv_bytes = None
                    else:
                        raise ValueError(f"unsupported HLS key method {seg.key_method}")
                    await run_blocking(
                        self.hass,
                        stream_remuxer.push_segment,
                        raw_seg,
                        key_bytes,
                        iv_bytes,
                    )
                    continue

                if seg.key_method == "AES-128" and seg.key_uri:
                    key_bytes = await self._resolve_key_bytes(sess, seg.key_uri, endpoints, key_cache)
                    plain_seg = await run_blocking(self.hass, decrypt_aes_cbc_pkcs7, raw_seg, key_bytes, seg.iv)
                elif seg.key_method == "NONE":
                    plain_seg = raw_seg
                else:
                    raise ValueError(f"unsupported HLS key method {seg.key_method}")

                if not plain_seg:
                    raise ValueError(f"segment {idx} is empty")
                if idx == 0 and plain_seg[:1] == b"\x47":
                    is_ts = True
                if is_ts and _NATIVE_REMUX_TS_TO_MP4 is not None:
                    ts_segments_mem.append(plain_seg)
                else:
                    ext = ".ts" if is_ts else ".mp4"
                    seg_path = work_dir / f"s{idx:03d}{ext}"
                    await run_blocking(self.hass, _write_segment_file_sync, seg_path, plain_seg)
                    part_paths.append(seg_path)

            out_mp4 = work_dir / "out.mp4"
            remuxed_in_rust = False
            if stream_remuxer is not None:
                outcome = await run_blocking(self.hass, stream_remuxer.finish_to_path, str(out_mp4))
                if outcome[0] == "native_mp4":
                    remuxed_in_rust = True
                else:
                    _, is_ts, fb_paths, fb_reason = outcome
                    part_paths = [Path(p) for p in fb_paths]
                    _LOG.debug("native streaming HLS remux fell back to ffmpeg: %s", fb_reason)
            elif is_ts and ts_segments_mem and _NATIVE_REMUX_TS_TO_MP4 is not None:
                try:
                    mp4_bytes = await run_blocking(self.hass, _NATIVE_REMUX_TS_TO_MP4, ts_segments_mem)
                    await run_blocking(self.hass, _write_segment_file_sync, out_mp4, mp4_bytes)
                    remuxed_in_rust = True
                except ValueError as remux_err:
                    _LOG.debug("native MPEG-TS remux fell back to ffmpeg: %s", remux_err)
                    for s_idx, s_buf in enumerate(ts_segments_mem):
                        seg_path = work_dir / f"s{s_idx:03d}.ts"
                        await run_blocking(self.hass, _write_segment_file_sync, seg_path, s_buf)
                        part_paths.append(seg_path)
                finally:
                    ts_segments_mem.clear()

            if not remuxed_in_rust:
                if len(part_paths) == 1 and not is_ts and not ffmpeg_bin:
                    out_mp4 = part_paths[0]
                else:
                    if not ffmpeg_bin:
                        raise RuntimeError("ffmpeg binary unavailable")
                    await self._concat_with_ffmpeg(ffmpeg_bin, work_dir, part_paths, out_mp4, is_ts=is_ts)

            thumb_bytes: bytes | None = None
            img_store_id = str(ev.get("img_store_id") or "").strip()
            if save_thumb and img_store_id:
                thumb_bytes = await self.manager.xiaomi.async_download_cloud_still_by_id(
                    did, file_id, img_store_id
                )

            safe_did = sanitize_did(did)
            stem = build_clip_stem(create_ms, file_id)
            dst_dir = root / safe_did
            dst_mp4 = dst_dir / f"{stem}.mp4"
            dst_thumb = dst_dir / f"{stem}.jpg"
            dst_json = dst_dir / f"{stem}.json"

            sidecar = {
                "did": did,
                "name": name,
                "model": model,
                "file_id": file_id,
                "event_type": event_type,
                "create_time_ms": create_ms,
                "duration_s": round(dur_s, 1),
                "is_over": bool(ev.get("is_over", True)),
            }
            skey = (safe_did, file_id)
            async with self._io_lock:
                if skey in self._deleted_fids:
                    raise _ClipDeletedError()
                total_bytes = await run_blocking(
                    self.hass,
                    _replace_clip_outputs_sync,
                    out_mp4,
                    dst_mp4,
                    thumb_bytes,
                    dst_thumb,
                    sidecar,
                    dst_json,
                )
            return {
                "did": safe_did,
                "raw_did": did,
                "name": name,
                "model": model,
                "file_id": file_id,
                "event_type": event_type,
                "create_time_ms": create_ms,
                "duration_s": round(dur_s, 1),
                "is_over": bool(ev.get("is_over", True)),
                "size_bytes": total_bytes,
                "filename": dst_mp4.name,
                "stem": stem,
                "has_thumb": bool(thumb_bytes),
                "path": str(dst_mp4),
                "media_content_id": f"media-source://{DOMAIN}/clips/{safe_did}/{dst_mp4.name}",
                "thumbnail_url": f"{CLIP_VIEW_URL_PREFIX}/{safe_did}/{dst_thumb.name}" if thumb_bytes else "",
            }
        finally:
            cleanup_task = asyncio.ensure_future(run_blocking(self.hass, shutil.rmtree, work_dir, True))
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                cleanup_task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
                raise
    def _find_camera_entity(self, did: str) -> tuple[Any | None, str]:
        mgr = getattr(self.runtime, "manager", None)
        objs = getattr(mgr, "objects", None)
        by_did = getattr(mgr, "_known_by_did", None)
        if isinstance(by_did, Mapping) and isinstance(objs, Mapping):
            for uid in by_did.get(did, ()):
                ent = objs.get(uid)
                eid = str(getattr(ent, "entity_id", "") or "")
                if eid.startswith("camera."):
                    return ent, eid
        if isinstance(objs, Mapping):
            for ent in objs.values():
                if getattr(ent, "did", None) == did:
                    eid = str(getattr(ent, "entity_id", "") or "")
                    if eid.startswith("camera."):
                        return ent, eid
        if self.hass is not None:
            with contextlib.suppress(Exception):
                dev_reg = dr.async_get(self.hass)
                ent_reg = er.async_get(self.hass)
                dev = get_device_by_did(dev_reg, did)
                dev_id = getattr(dev, "id", None) if dev is not None else None
                if dev_id:
                    for ent in iter_entity_entries(ent_reg):
                        eid = str(getattr(ent, "entity_id", "") or "")
                        if eid.startswith("camera.") and getattr(ent, "device_id", None) == dev_id:
                            return None, eid
        return None, ""
    def _find_camera_entity_id(self, did: str) -> str:
        return self._find_camera_entity(did)[1]
    def _notify_camera_state(self, did: str) -> None:
        ent, _eid = self._find_camera_entity(did)
        write_state = getattr(ent, "async_write_ha_state", None) if ent is not None else None
        if callable(write_state):
            with contextlib.suppress(Exception):
                write_state()

    async def async_sync(
        self,
        *,
        did: str | None = None,
        lookback_h: int = 24,
        limit: int = 12,
        skip_if_busy: bool = False,
        session: Any = None,
    ) -> dict[str, Any]:
        """Download newly completed SmartCamera event clips and enforce capacity caps."""
        if skip_if_busy and self._lock.locked():
            return {"ok": True, "busy": True, "saved": 0, "skipped": 0, "errors": 0}
        try:
            async with self._lock:
                cfg = self.config()
                self._sync_dir_key(str(cfg.get("storage_dir") or ""))
                dir_gen = self._dir_gen
                if not self.manager.xiaomi.is_ready():
                    _LOG.debug("video archive sync skipped: xiaomi_auth_unready (did=%s)", did or "*")
                    return {"ok": True, "saved": 0, "skipped": 0, "errors": 0, "reason": "xiaomi_auth_unready"}
                root = await run_blocking(self.hass, resolve_archive_dir, self.hass, cfg["storage_dir"], validate_writable=True)
                ensure_clip_view_registered(self.hass)
                if self._dir_gen != dir_gen:
                    _LOG.debug("video archive sync aborted: storage_dir changed during probe")
                    return {"ok": True, "saved": 0, "skipped": 0, "errors": 0}
                await self._ensure_seen_loaded(root)

                targets = self._target_entries(only_did=did)
                if not targets:
                    eligible_count = len(self._eligible_entries())
                    selected_list = cfg.get("devices") or []
                    sel_mode = str(cfg.get("selection_mode") or ("selected" if selected_list else "all")).strip().lower()
                    _LOG.debug(
                        "video archive sync skipped: no target devices (only_did=%s, eligible_count=%d, selection_mode=%s, selected_count=%d)",
                        did or "*",
                        eligible_count,
                        sel_mode,
                        len(selected_list),
                    )
                    return {"ok": True, "saved": 0, "skipped": 0, "errors": 0}

                _LOG.debug(
                    "video archive sync starting: target_count=%d dids=%s lookback_h=%d limit=%d",
                    len(targets),
                    [t[0] for t in targets],
                    lookback_h,
                    limit,
                )

                await self.manager.supervisor.async_has_ffmpeg()
                ffmpeg_bin = self.manager.supervisor.ffmpeg_path
                endpoints = self.manager.xiaomi._endpoints()
                max_clip_bytes = min(_MAX_CLIP_BYTES_HARD, int(cfg["max_mb"]) * 1024 * 1024)

                if session is None:
                    from homeassistant.helpers.aiohttp_client import async_get_clientsession

                    session = async_get_clientsession(self.hass)

                now_ms = int(time.time() * 1000)
                begin_ms = max(0, now_ms - max(1, int(lookback_h)) * 3600_000)
                saved = 0
                skipped = 0
                errors = 0
                last_err = ""

                for t_did, t_name, t_model in targets:
                    sdid = sanitize_did(t_did)
                    try:
                        events = await self.manager.xiaomi.async_list_cloud_events(
                            t_did, t_model, begin_ms=begin_ms, end_ms=now_ms + 60_000, limit=limit
                        )
                    except Exception as err:
                        errors += 1
                        last_err = scrub_media_url(str(err) or type(err).__name__)[:200]
                        _LOG.warning("video archive eventlist failed for %s (%s)", t_did, type(err).__name__)
                        continue

                    _LOG.debug(
                        "video archive eventlist for %s (%s): %d event(s)",
                        t_did,
                        t_model,
                        len(events),
                    )

                    for ev in sorted(events, key=lambda e: int(e.get("create_time_ms") or 0)):
                        fid = str(ev["file_id"])
                        skey = (sdid, fid)
                        dur_s = _safe_duration_s(ev.get("duration_s"))
                        is_over = bool(ev.get("is_over", True))
                        create_ms = int(ev.get("create_time_ms") or 0)
                        if not is_over and create_ms > 0 and (now_ms - create_ms) < 120_000:
                            self._schedule_debounced_sync(t_did, _INCOMPLETE_RETRY_S)
                            skipped += 1
                            continue
                        if skey in self._deleted_fids:
                            skipped += 1
                            continue
                        prev = self._seen.get(skey)
                        if prev is not None:
                            prev_dur, prev_over = prev
                            if prev_over or (dur_s < prev_dur + 2.0 and not is_over):
                                skipped += 1
                                continue
                        elif create_ms > 0:
                            disk_state = await run_blocking(
                                self.hass, _read_disk_clip_state_sync, root, sdid, create_ms, fid
                            )
                            if disk_state is not None:
                                disk_dur, disk_over = disk_state
                                if disk_over or (dur_s < disk_dur + 2.0 and not is_over):
                                    self._record_seen(sdid, fid, disk_dur, disk_over)
                                    skipped += 1
                                    continue
                        try:
                            saved_row = await self._download_and_save_clip(
                                root=root,
                                ev=ev,
                                name=t_name,
                                endpoints=endpoints,
                                ffmpeg_bin=ffmpeg_bin,
                                max_clip_bytes=max_clip_bytes,
                                save_thumb=bool(cfg["save_thumbnail"]),
                                sess=session,
                            )
                        except asyncio.CancelledError:
                            raise
                        except _ClipDeletedError:
                            skipped += 1
                            continue
                        except Exception as err:
                            errors += 1
                            last_err = scrub_media_url(str(err) or type(err).__name__)[:200]
                            _LOG.warning(
                                "video archive clip download failed for %s (%s)",
                                t_did,
                                type(err).__name__,
                            )
                            continue

                        if skey in self._deleted_fids:
                            skipped += 1
                            continue
                        if self._dir_gen != dir_gen:
                            return {"ok": True, "saved": saved, "skipped": skipped, "errors": errors}
                        saved += 1
                        self._record_seen(sdid, fid, dur_s, is_over)
                        existing_latest = self._last_clip_by_did.get(t_did) or self._last_clip_by_did.get(sdid)
                        new_ts = int(saved_row["create_time_ms"] or 0)
                        if existing_latest is None or new_ts >= int(existing_latest.get("create_time_ms") or 0):
                            self._last_clip_by_did[t_did] = {
                                "create_time_ms": saved_row["create_time_ms"],
                                "event_type": saved_row["event_type"],
                                "media_content_id": saved_row["media_content_id"],
                                "duration_s": saved_row["duration_s"],
                            }
                        self.manager.xiaomi.invalidate_still(t_did)
                        self._notify_camera_state(t_did)

                        bus = getattr(self.hass, "bus", None)
                        fire = getattr(bus, "async_fire", None)
                        if callable(fire):
                            fire(
                                EVENT_CLIP_SAVED,
                                {
                                    "did": t_did,
                                    "name": t_name,
                                    "model": t_model,
                                    "entity_id": self._find_camera_entity_id(t_did),
                                    "file_id": fid,
                                    "event_type": saved_row["event_type"],
                                    "create_time_ms": saved_row["create_time_ms"],
                                    "duration_s": saved_row["duration_s"],
                                    "size_bytes": saved_row["size_bytes"],
                                    "filename": saved_row["filename"],
                                    "path": saved_row["path"],
                                    "media_content_id": saved_row["media_content_id"],
                                    "thumbnail_url": saved_row["thumbnail_url"],
                                },
                            )

                prune_res = await self.async_prune()
                self._last_sync_at = time.time()
                self._last_error = last_err if errors > 0 else ""
                return {
                    "ok": True,
                    "saved": saved,
                    "skipped": skipped,
                    "errors": errors,
                    "pruned": prune_res,
                }
        finally:
            if (
                not self._stopped
                and (self._pending_sync_all or self._pending_sync_dids)
                and self.config()["enabled"]
            ):
                self._schedule_followup_sync(delay_s=0.0)
    async def async_prune(self) -> dict[str, int]:
        """Run retention cleanup on the current archive directory."""
        cfg = self.config()
        root = await run_blocking(self.hass, resolve_archive_dir, self.hass, cfg["storage_dir"], validate_writable=False)

        def _run() -> tuple[dict[str, int], dict[str, dict[str, Any] | None]]:
            affected: dict[str, dict[str, Any] | None] = {}
            res = prune_archive_sync(
                root,
                max_mb=int(cfg["max_mb"]),
                max_days=int(cfg["max_days"]),
                max_files=int(cfg["max_files"]),
                device_overrides=cfg.get("device_overrides") or None,
                affected_out=affected,
            )
            return res, affected

        res, affected = await run_blocking(self.hass, _run)
        for sdid, newest in affected.items():
            self._set_last_clip_for_did(sdid, newest)
        return res
    async def async_resolve_clip_file(self, did: str, filename: str) -> tuple[Path, str] | None:
        """Resolve one archived ``.mp4`` or ``.jpg`` file path safely inside executor."""
        cfg = self.config()
        root = await run_blocking(self.hass, resolve_archive_dir, self.hass, cfg["storage_dir"], validate_writable=False)
        return await run_blocking(self.hass, resolve_clip_file_sync, root, did, filename)
    async def async_delete_clip(self, did: str, filename: str) -> bool:
        """Delete one archived ``.mp4`` clip and its paired thumbnail/metadata."""
        cfg = self.config()
        root = await run_blocking(self.hass, resolve_archive_dir, self.hass, cfg["storage_dir"], validate_writable=False)
        async with self._io_lock:
            deleted, fid, newest = await run_blocking(
                self.hass, _delete_clip_with_meta_sync, root, did, filename
            )
            if deleted:
                if fid:
                    dkey = (sanitize_did(did), fid)
                    self._seen.pop(dkey, None)
                    self._deleted_fids[dkey] = None
                    while len(self._deleted_fids) > _MAX_DELETED_CLIPS:
                        self._deleted_fids.pop(next(iter(self._deleted_fids)), None)
                self._set_last_clip_for_did(did, newest)
        return deleted
    async def async_list_clips(
        self,
        *,
        did: str | None = None,
        limit: int = 60,
        signed: bool = True,
    ) -> list[dict[str, Any]]:
        """List archived clips newest-first with signed playback/thumbnail URLs."""
        ensure_clip_view_registered(self.hass)
        cfg = self.config()
        root = await run_blocking(
            self.hass,
            resolve_archive_dir,
            self.hass,
            cfg["storage_dir"],
            validate_writable=False,
        )
        clips = await run_blocking(
            self.hass,
            _scan_clips_sync,
            root,
            limit=limit,
            did_filter=did,
        )
        out: list[dict[str, Any]] = []
        for c in clips:
            sdid = str(c["did"])
            stem = str(c["stem"])
            mp4_url = f"{CLIP_VIEW_URL_PREFIX}/{sdid}/{c['filename']}"
            thumb_url = f"{CLIP_VIEW_URL_PREFIX}/{sdid}/{stem}.jpg" if c.get("has_thumb") else ""
            if signed:
                mp4_url = _sign_clip_url(self.hass, mp4_url)
                if thumb_url:
                    thumb_url = _sign_clip_url(self.hass, thumb_url)
            out.append({
                "did": sdid,
                "filename": c["filename"],
                "stem": stem,
                "name": c["name"],
                "model": c["model"],
                "event_type": c["event_type"],
                "create_time_ms": c["create_time_ms"],
                "duration_s": c["duration_s"],
                "is_over": c["is_over"],
                "size_bytes": c["size_bytes"],
                "has_thumb": c["has_thumb"],
                "url": mp4_url,
                "thumb_url": thumb_url,
                "media_content_id": c["media_content_id"],
            })
        return out
    async def async_status(self) -> dict[str, Any]:
        """Return archive settings, disk usage, ffmpeg readiness, and per-device stats."""
        cfg = self.config()
        await self.manager.supervisor.async_has_ffmpeg()
        snap = await run_blocking(self.hass, _storage_probe_sync, self.hass, cfg["storage_dir"])
        by_did = snap.get("by_did") or {}
        selected_set = set(cfg.get("devices") or [])
        mode = str(cfg.get("selection_mode") or ("selected" if selected_set else "all")).strip().lower()
        overrides = cfg.get("device_overrides") or {}
        eligible_rows: list[dict[str, Any]] = []
        eligible_sdids: set[str] = set()
        eligible_by_sdid: dict[str, str] = {}
        for dev in self.eligible_devices():
            sdid = dev["sanitized_did"]
            eligible_sdids.add(sdid)
            eligible_by_sdid[sdid] = dev["did"]
            per_dev = by_did.get(sdid) or {}
            eligible_rows.append({
                **dev,
                "selected": mode == "all" or dev["did"] in selected_set,
                "clip_count": int(per_dev.get("clip_count") or 0),
                "total_bytes": int(per_dev.get("total_bytes") or 0),
                "last_clip_time_ms": int(per_dev.get("last_clip_time_ms") or 0),
                "last_event_type": str(per_dev.get("last_event_type") or ""),
                "override": dict(overrides.get(dev["did"]) or {}),
            })
        for c in snap.get("clips") or ():
            sdid = str(c.get("did") or "")
            if not sdid:
                continue
            summary = {
                "create_time_ms": c.get("create_time_ms") or 0,
                "event_type": c.get("event_type") or "Event",
                "media_content_id": c.get("media_content_id") or "",
                "duration_s": c.get("duration_s") or 0.0,
            }
            self._last_clip_by_did.setdefault(sdid, summary)
            raw_did = eligible_by_sdid.get(sdid)
            if raw_did and raw_did != sdid:
                self._last_clip_by_did.setdefault(raw_did, summary)
        archived_only = [
            dict(row)
            for sdid, row in sorted(by_did.items())
            if sdid not in eligible_sdids
        ]
        return {
            "config": cfg,
            "resolved_dir": snap["resolved_dir"],
            "default_dir": snap["default_dir"],
            "clip_count": snap["clip_count"],
            "total_bytes": snap["total_bytes"],
            "disk_free_bytes": snap["disk_free_bytes"],
            "disk_total_bytes": snap["disk_total_bytes"],
            "ffmpeg_available": bool(self.manager.supervisor.ffmpeg_path),
            "last_sync_at": self._last_sync_at,
            "last_error": self._last_error,
            "eligible_devices": eligible_rows,
            "archived_only_devices": archived_only,
            "by_did": by_did,
            "busy": self._lock.locked(),
        }
    async def async_device_summary(self, did: str) -> dict[str, Any]:
        """Return archive quota, clip count, and latest clip summary for one camera did."""
        cfg = self.config()
        sdid = sanitize_did(did)
        snap = await run_blocking(
            self.hass,
            _storage_probe_sync,
            self.hass,
            cfg["storage_dir"],
            did_filter=sdid,
            limit=1,
        )
        eligible_map = {d: (n, m) for d, n, m in self._eligible_entries()}
        is_eligible = did in eligible_map
        selected_list = cfg.get("devices") or []
        mode = str(cfg.get("selection_mode") or ("selected" if selected_list else "all")).strip().lower()
        is_selected = is_eligible and (mode == "all" or did in selected_list)
        per_dev = (snap.get("by_did") or {}).get(sdid) or {}
        return {
            "did": did,
            "sanitized_did": sdid,
            "name": eligible_map[did][0] if is_eligible else str(per_dev.get("name") or did),
            "model": eligible_map[did][1] if is_eligible else str(per_dev.get("model") or ""),
            "entity_id": self._find_camera_entity_id(did),
            "eligible": is_eligible,
            "enabled": bool(cfg.get("enabled", False)),
            "selection_mode": mode,
            "selected": is_selected,
            "override": dict((cfg.get("device_overrides") or {}).get(did) or {}),
            "clip_count": int(per_dev.get("clip_count") or 0),
            "total_bytes": int(per_dev.get("total_bytes") or 0),
            "last_clip_time_ms": int(per_dev.get("last_clip_time_ms") or 0),
            "last_event_type": str(per_dev.get("last_event_type") or ""),
            "last_filename": str(per_dev.get("last_filename") or ""),
        }
    def last_clip(self, did: str) -> dict[str, Any] | None:
        """Return metadata of the most recently archived clip for *did* if known."""
        return self._last_clip_by_did.get(did) or self._last_clip_by_did.get(sanitize_did(did))
