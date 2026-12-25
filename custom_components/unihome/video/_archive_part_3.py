# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import archive as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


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
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))
def normalize_archive_options(raw: Any) -> dict[str, Any]:
    """Return validated, clamped local video clip archive options."""
    src = raw if isinstance(raw, Mapping) else {}
    raw_dir = str(src.get("storage_dir") or "").replace("\x00", "").strip()[:512]
    max_mb = _clamp_int(src.get("max_mb", DEFAULT_ARCHIVE_OPTIONS["max_mb"]), 2048, 50, 1_048_576)
    max_days = _clamp_int(src.get("max_days", DEFAULT_ARCHIVE_OPTIONS["max_days"]), 30, 0, 3650)
    max_files = _clamp_int(src.get("max_files", DEFAULT_ARCHIVE_OPTIONS["max_files"]), 0, 0, 100_000)
    raw_poll = src.get("poll_interval_s", DEFAULT_ARCHIVE_OPTIONS["poll_interval_s"])
    try:
        poll_val = int(raw_poll)
    except (TypeError, ValueError):
        poll_val = int(DEFAULT_ARCHIVE_OPTIONS["poll_interval_s"])
    poll_s = 0 if poll_val <= 0 else max(60, min(86400, poll_val))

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
            v_days = raw_ov.get("max_days")
            if v_days not in (None, ""):
                try:
                    if int(v_days) >= 0:
                        cleaned["max_days"] = _clamp_int(v_days, 30, 0, 3650)
                except (TypeError, ValueError):
                    pass
            v_files = raw_ov.get("max_files")
            if v_files not in (None, ""):
                try:
                    if int(v_files) >= 0:
                        cleaned["max_files"] = _clamp_int(v_files, 0, 0, 100_000)
                except (TypeError, ValueError):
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
                next_dur = max(0.0, float(dur_part))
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
        parsed = json.loads(json_path.read_text(encoding="utf-8"))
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
    with contextlib.suppress(TypeError, ValueError):
        clip["duration_s"] = round(max(0.0, float(meta.get("duration_s") or 0.0)), 1)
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
