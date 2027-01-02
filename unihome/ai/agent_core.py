"""Clean-room lightweight AI agent primitives for UniHome.

Provides three composable building blocks mirroring ``smartcore-gemini`` (with automatic
native Rust delegation when exposed by ``unihome_core`` and full pure-Python fallback):

* :class:`HouseholdTaskEngine` & :class:`ActionLedger`: multi-rule household tasks with
  asymmetric entry/exit hysteresis, precondition ``guard`` rules blocking sibling triggers,
  per-device action concurrency slots, and a bounded action ledger for echo/conflict guards.
* :class:`HomeMemoryStore`: structured long-term preferences, feedback, habits, and facts
  with CJK/ASCII relevance scoring, exponential time decay, JSON persistence, and compact
  prompt rendering.
* :class:`VisionMotionGate` & :func:`analyze_luma_diff`: lightweight 8-bit luma frame-diff
  motion gate and active-region Smart Crop bounding-box calculator (zero ML runtime deps).
"""
from __future__ import annotations

import json
import math
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .catalog import clean_text
from .rules import _cmp

_NATIVE_CORE = __import__("unihome.core.native", fromlist=["get_native_core"]).get_native_core()
_NATIVE_ANALYZE_LUMA = getattr(_NATIVE_CORE, "vision_analyze_luma_diff_py", None)

MEMORY_KINDS = ("preference", "feedback", "habit", "fact")
_KIND_BOOST = {
    "feedback": 1.35,
    "preference": 1.25,
    "habit": 1.10,
    "fact": 1.00,
}
_KIND_LABEL = {
    "preference": "pref",
    "feedback": "feedback",
    "habit": "habit",
    "fact": "fact",
}


# ---------------------------------------------------------------------------
# 1. ActionLedger & HouseholdTaskEngine
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ActionLedgerEntry:
    action_id: int
    task_id: str
    rule_id: str
    trigger_event_id: str
    device: str
    target: str
    value: Any
    source: str
    ts_s: float
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "task_id": self.task_id,
            "rule_id": self.rule_id,
            "trigger_event_id": self.trigger_event_id,
            "device": self.device,
            "target": self.target,
            "value": self.value,
            "source": self.source,
            "ts_s": self.ts_s,
            "status": self.status,
        }


class ActionLedger:
    """Bounded audit ledger linking executed actions back to their triggering event."""

    __slots__ = ("_entries", "_max_entries", "_next_id")

    def __init__(self, max_entries: int = 256) -> None:
        self._max_entries = max(16, min(4096, int(max_entries)))
        self._next_id = 1
        self._entries: deque[ActionLedgerEntry] = deque(maxlen=self._max_entries)

    def __len__(self) -> int:
        return len(self._entries)

    def record(
        self,
        *,
        task_id: str = "",
        rule_id: str = "",
        trigger_event_id: str = "",
        device: str,
        target: str,
        value: Any = None,
        source: str = "",
        ts_s: float | None = None,
        status: str = "ok",
    ) -> ActionLedgerEntry:
        entry = ActionLedgerEntry(
            action_id=self._next_id,
            task_id=str(task_id),
            rule_id=str(rule_id),
            trigger_event_id=str(trigger_event_id),
            device=str(device),
            target=str(target),
            value=value,
            source=str(source),
            ts_s=time.monotonic() if ts_s is None else float(ts_s),
            status=str(status),
        )
        self._next_id += 1
        self._entries.append(entry)
        return entry

    def is_recent_echo(self, device: str, target: str, now_s: float, echo_s: float = 5.0) -> bool:
        if echo_s <= 0:
            return False
        for e in reversed(self._entries):
            age = now_s - e.ts_s
            if age > echo_s:
                break
            if age >= 0 and e.device == device and e.target == target and e.status == "ok":
                return True
        return False

    def conflict_rule(
        self,
        device: str,
        target: str,
        value: Any,
        rule_id: str,
        now_s: float,
        fight_s: float = 300.0,
    ) -> str | None:
        if fight_s <= 0:
            return None
        for e in reversed(self._entries):
            age = now_s - e.ts_s
            if age > fight_s:
                break
            if (
                age >= 0
                and e.device == device
                and e.target == target
                and e.status == "ok"
                and e.rule_id
                and e.rule_id != rule_id
                and e.value != value
            ):
                return e.rule_id
        return None

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        n = max(0, min(int(limit), len(self._entries)))
        out: list[dict[str, Any]] = []
        for i, e in enumerate(reversed(self._entries)):
            if i >= n:
                break
            out.append(e.to_dict())
        return out


@dataclass(slots=True)
class _RuleRuntime:
    phase: str = "idle"
    last_fire_s: float | None = None
    hour_fires: deque[float] = field(default_factory=deque)


class HouseholdTaskEngine:
    """Multi-rule household task evaluator with guard gating, hysteresis, and device slots."""

    __slots__ = ("_runtime", "_slots", "_tasks", "_watch_cache", "echo_s", "fight_s", "ledger")

    def __init__(
        self,
        *,
        ledger_capacity: int = 256,
        echo_s: float = 5.0,
        fight_s: float = 300.0,
    ) -> None:
        self._tasks: dict[str, dict[str, Any]] = {}
        self._runtime: dict[tuple[str, str], _RuleRuntime] = {}
        self._slots: dict[str, tuple[str, float]] = {}
        self._watch_cache: tuple[frozenset[str], frozenset[tuple[str, str]]] | None = None
        self.ledger = ActionLedger(ledger_capacity)
        self.echo_s = max(0.0, float(echo_s))
        self.fight_s = max(0.0, float(fight_s))

    def upsert_task(self, task: Mapping[str, Any]) -> None:
        tid = str(task["id"])
        self._tasks[tid] = dict(task)
        self._watch_cache = None

    def remove_task(self, task_id: str) -> bool:
        removed = self._tasks.pop(task_id, None) is not None
        if removed:
            self._watch_cache = None
            for k in [key for key in self._runtime if key[0] == task_id]:
                del self._runtime[k]
        return removed

    def list_tasks(self) -> list[dict[str, Any]]:
        return [dict(self._tasks[k]) for k in sorted(self._tasks)]

    def to_store(self) -> list[dict[str, Any]]:
        return self.list_tasks()[:32]

    def load_tasks(self, raw: Any) -> None:
        self._tasks.clear()
        self._runtime.clear()
        self._watch_cache = None
        if not isinstance(raw, list):
            return
        for item in raw[:32]:
            if isinstance(item, Mapping) and isinstance(item.get("id"), str) and item["id"].strip():
                self._tasks[str(item["id"]).strip()] = dict(item)

    def watched_scope(self) -> tuple[frozenset[str], frozenset[tuple[str, str]]]:
        """Return cached ``(watched_dids, watched_(did, prop_id))`` across enabled tasks."""
        if self._watch_cache is None:
            dids: set[str] = set()
            keys: set[tuple[str, str]] = set()
            for task in self._tasks.values():
                if not task.get("enabled", True):
                    continue
                for rule in task.get("rules") or ():
                    if not isinstance(rule, Mapping):
                        continue
                    for c in (*(rule.get("entry_conditions") or ()), *(rule.get("exit_conditions") or ())):
                        if isinstance(c, Mapping) and c.get("device") and c.get("prop"):
                            d = str(c["device"])
                            p = str(c["prop"])
                            dids.add(d)
                            keys.add((d, p))
            self._watch_cache = (frozenset(dids), frozenset(keys))
        return self._watch_cache

    def rule_phase(self, task_id: str, rule_id: str) -> str:
        rt = self._runtime.get((task_id, rule_id))
        return rt.phase if rt is not None else "idle"

    def try_acquire_device_slot(
        self,
        device: str,
        owner: str,
        now_s: float,
        lease_s: float = 5.0,
    ) -> bool:
        lease = max(0.1, min(600.0, float(lease_s)))
        existing = self._slots.get(device)
        if existing is not None and existing[1] > now_s and existing[0] != owner:
            return False
        self._slots[device] = (owner, now_s + lease)
        return True

    def release_device_slot(self, device: str, owner: str) -> bool:
        existing = self._slots.get(device)
        if existing is not None and existing[0] == owner:
            del self._slots[device]
            return True
        return False

    @staticmethod
    def _eval_conditions(
        conds: Sequence[Mapping[str, Any]],
        state: Mapping[tuple[str, str], Any],
    ) -> bool:
        if not conds:
            return False
        for c in conds:
            key = (str(c["device"]), str(c["prop"]))
            if key not in state:
                return False
            if not _cmp(str(c["op"]), state[key], c.get("value")):
                return False
        return True

    def evaluate(
        self,
        state: Mapping[tuple[str, str], Any],
        *,
        trigger_event_id: str = "",
        now_s: float | None = None,
    ) -> list[dict[str, Any]]:
        now = time.monotonic() if now_s is None else float(now_s)
        fired: list[dict[str, Any]] = []

        for tid in sorted(self._tasks):
            task = self._tasks[tid]
            if not task.get("enabled", True):
                continue
            rules = task.get("rules") or ()

            # Pass 1: Guard rules
            guards_ok = True
            for rule in rules:
                if rule.get("role", "trigger") != "guard":
                    continue
                rid = str(rule["id"])
                rt = self._runtime.setdefault((tid, rid), _RuleRuntime())
                entry_ok = self._eval_conditions(rule.get("entry_conditions") or (), state)
                exit_conds = rule.get("exit_conditions") or ()
                exit_ok = self._eval_conditions(exit_conds, state) if exit_conds else not entry_ok
                if rt.phase == "idle" and entry_ok:
                    rt.phase = "active"
                elif rt.phase == "active" and exit_ok:
                    rt.phase = "idle"
                if rt.phase != "active":
                    guards_ok = False

            # Pass 2: Trigger rules
            for rule in rules:
                if rule.get("role", "trigger") != "trigger":
                    continue
                rid = str(rule["id"])
                rt = self._runtime.setdefault((tid, rid), _RuleRuntime())
                entry_ok = self._eval_conditions(rule.get("entry_conditions") or (), state)
                exit_conds = rule.get("exit_conditions") or ()
                exit_ok = self._eval_conditions(exit_conds, state) if exit_conds else not entry_ok

                if rt.phase == "active":
                    if exit_ok:
                        rt.phase = "idle"
                    continue
                if not entry_ok or not guards_ok:
                    continue

                cooldown_s = max(0.0, float(rule.get("cooldown_s", 30.0)))
                if rt.last_fire_s is not None and now - rt.last_fire_s < cooldown_s:
                    continue
                while rt.hour_fires and now - rt.hour_fires[0] >= 3600.0:
                    rt.hour_fires.popleft()
                max_per_hour = int(rule.get("max_per_hour", 12))
                if max_per_hour > 0 and len(rt.hour_fires) >= max_per_hour:
                    continue

                actions = list(rule.get("actions") or ())
                conflicted = False
                for act in actions:
                    target = str(act.get("prop") or act.get("action") or "")
                    if self.ledger.conflict_rule(
                        str(act["device"]), target, act.get("value"), rid, now, self.fight_s
                    ):
                        conflicted = True
                        break
                if conflicted:
                    continue

                rt.phase = "active"
                rt.last_fire_s = now
                rt.hour_fires.append(now)
                fired.append(
                    {
                        "task_id": tid,
                        "rule_id": rid,
                        "trigger_event_id": trigger_event_id,
                        "actions": actions,
                    }
                )

        return fired


# ---------------------------------------------------------------------------
# 2. HomeMemoryStore
# ---------------------------------------------------------------------------


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
    )


def tokenize_terms(text: str) -> set[str]:
    """Extract normalized ASCII words + CJK unigrams/bigrams without external NLP deps."""
    out: set[str] = set()
    ascii_buf: list[str] = []
    prev_cjk: str | None = None
    for ch in text:
        if (ch.isascii() and ch.isalnum()) or ch == "_":
            prev_cjk = None
            ascii_buf.append(ch.lower())
        else:
            if len(ascii_buf) >= 2:
                out.add("".join(ascii_buf))
            ascii_buf.clear()
            if _is_cjk(ch):
                out.add(ch)
                if prev_cjk is not None:
                    out.add(prev_cjk + ch)
                prev_cjk = ch
            else:
                prev_cjk = None
    if len(ascii_buf) >= 2:
        out.add("".join(ascii_buf))
    return out


class HomeMemoryStore:
    """Lightweight structured home memory with CJK/ASCII scoring and exponential time decay."""

    __slots__ = ("_entries", "_max_entries", "_next_seq")

    def __init__(self, max_entries: int = 128) -> None:
        self._max_entries = max(8, min(2048, int(max_entries)))
        self._next_seq = 1
        self._entries: list[dict[str, Any]] = []

    def __len__(self) -> int:
        return len(self._entries)

    def upsert(
        self,
        *,
        kind: str = "preference",
        scope: str = "global",
        text: str,
        tags: Sequence[str] = (),
        weight: float = 1.0,
        entry_id: str | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        k = kind if kind in MEMORY_KINDS else "fact"
        sc = clean_text(scope, 48).lower() or "global"
        txt = clean_text(text, 240)
        w = float(weight) if isinstance(weight, (int, float)) and math.isfinite(weight) else 1.0
        w = max(0.1, min(5.0, w))
        ts = time.time() if now_ts is None else float(now_ts)
        clean_tags = [clean_text(t, 32).lower() for t in tags if clean_text(t, 32)][:8]

        for e in self._entries:
            if (entry_id and e["id"] == entry_id) or (
                e["kind"] == k and e["scope"] == sc and e["text"].lower() == txt.lower()
            ):
                e["text"] = txt
                e["tags"] = clean_tags
                e["weight"] = w
                e["updated_ts"] = ts
                e["hits"] = int(e.get("hits", 1)) + 1
                return dict(e)

        assigned_id = clean_text(entry_id, 32) if entry_id else ""
        if not assigned_id:
            assigned_id = f"mem_{self._next_seq}"
            self._next_seq += 1

        entry = {
            "id": assigned_id,
            "kind": k,
            "scope": sc,
            "text": txt,
            "tags": clean_tags,
            "weight": w,
            "created_ts": ts,
            "updated_ts": ts,
            "hits": 1,
        }
        self._entries.append(entry)
        if len(self._entries) > self._max_entries:
            self._evict_lowest(ts)
        return dict(entry)

    def remove(self, entry_id: str) -> bool:
        before = len(self._entries)
        self._entries = [e for e in self._entries if e["id"] != entry_id]
        return len(self._entries) < before

    def _evict_lowest(self, now_ts: float) -> None:
        if not self._entries:
            return
        worst_idx = 0
        worst_score = float("inf")
        for i, e in enumerate(self._entries):
            age_days = max(0.0, now_ts - float(e["updated_ts"])) / 86400.0
            decay = 0.5 ** (age_days / 30.0)
            s = (
                float(e["weight"])
                * _KIND_BOOST.get(e["kind"], 1.0)
                * decay
                * (1.0 + math.log1p(int(e.get("hits", 1))) * 0.2)
            )
            if s < worst_score:
                worst_score = s
                worst_idx = i
        self._entries.pop(worst_idx)

    def query(
        self,
        query_text: str,
        *,
        scope: str | None = None,
        now_ts: float | None = None,
        top_k: int = 4,
        half_life_days: float = 30.0,
    ) -> list[dict[str, Any]]:
        if not self._entries or top_k <= 0:
            return []
        ts = time.time() if now_ts is None else float(now_ts)
        q_tokens = tokenize_terms(query_text)
        sc_norm = clean_text(scope, 48).lower() if scope else ""
        hl = max(1.0, min(3650.0, float(half_life_days)))

        scored: list[tuple[float, str, dict[str, Any]]] = []
        for e in self._entries:
            doc = f"{e['scope']} {e['text']} {' '.join(e.get('tags') or ())}"[:256]
            d_tokens = tokenize_terms(doc)
            if not q_tokens:
                overlap = 0.35
            else:
                hits = len(q_tokens & d_tokens)
                overlap = (
                    hits / (math.sqrt(len(q_tokens)) * math.sqrt(max(1, len(d_tokens))))
                    if hits > 0
                    else 0.0
                )

            if sc_norm:
                if e["scope"] == sc_norm:
                    scope_boost = 1.45
                elif e["scope"] == "global":
                    scope_boost = 1.0
                else:
                    scope_boost = 0.65
            else:
                scope_boost = 1.0

            if q_tokens and overlap == 0.0 and scope_boost <= 1.0:
                continue

            age_days = max(0.0, ts - float(e["updated_ts"])) / 86400.0
            decay = 0.5 ** (age_days / hl)
            base = overlap if overlap > 0.0 else 0.12
            score = (
                base
                * float(e["weight"])
                * _KIND_BOOST.get(e["kind"], 1.0)
                * scope_boost
                * decay
                * (1.0 + math.log1p(int(e.get("hits", 1))) * 0.15)
            )
            scored.append((score, e["id"], dict(e)))

        scored.sort(key=lambda item: (-item[0], item[1]))
        return [{"entry": item[2], "score": item[0]} for item in scored[:top_k]]

    def render_prompt_context(
        self,
        query_text: str,
        *,
        scope: str | None = None,
        now_ts: float | None = None,
        top_k: int = 4,
        max_chars: int = 200,
    ) -> str:
        if max_chars < 16:
            return ""
        hits = self.query(query_text, scope=scope, now_ts=now_ts, top_k=top_k)
        parts: list[str] = []
        used = 0
        for m in hits:
            e = m["entry"]
            line = f"[{_KIND_LABEL.get(e['kind'], 'fact')}:{e['scope']}] {e['text']}"
            sep_len = 2 if parts else 0
            if used + sep_len + len(line) > max_chars:
                break
            parts.append(line)
            used += sep_len + len(line)
        return "; ".join(parts)

    def list_entries(self) -> list[dict[str, Any]]:
        return [dict(e) for e in self._entries]

    def to_store(self) -> list[dict[str, Any]]:
        return self.list_entries()[: self._max_entries]

    def load_entries(self, raw: Any) -> None:
        self._entries.clear()
        self._next_seq = 1
        if not isinstance(raw, list):
            return
        for item in raw[: self._max_entries]:
            if isinstance(item, Mapping) and isinstance(item.get("text"), str) and item["text"].strip():
                e = dict(item)
                eid = str(e.get("id") or f"mem_{self._next_seq}")
                e["id"] = eid
                self._entries.append(e)
                if eid.startswith("mem_") and eid[4:].isdigit():
                    self._next_seq = max(self._next_seq, int(eid[4:]) + 1)
                else:
                    self._next_seq += 1


    def to_json(self) -> str:
        return json.dumps(
            {
                "max_entries": self._max_entries,
                "next_seq": self._next_seq,
                "entries": self._entries,
            },
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, raw: str) -> HomeMemoryStore:
        obj = json.loads(raw)
        store = cls(max_entries=int(obj.get("max_entries", 128)))
        store._next_seq = max(1, int(obj.get("next_seq", 1)))
        raw_entries = obj.get("entries")
        if isinstance(raw_entries, list):
            store._entries = [dict(e) for e in raw_entries[: store._max_entries] if isinstance(e, Mapping)]
        return store

_MEM_PREFIXES_ZH = ("记住：", "记住:", "请记住：", "请记住:", "请记住", "帮我记住", "以后记住", "记住")
_MEM_PREFIXES_EN = ("remember:", "remember that ", "remember ", "note that ")
_FORGET_PREFIXES_ZH = ("忘记：", "忘记:", "忘掉：", "忘掉:", "别记了：", "别记了:", "别记了", "忘记", "忘掉")
_FORGET_PREFIXES_EN = ("forget:", "forget that ", "forget ")
_FEEDBACK_HINTS = ("太亮", "太暗", "太冷", "太热", "太吵", "别关", "不要关", "别开", "too bright", "too cold", "too hot", "don't turn")
_SCOPE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("bedroom", ("卧室", "主卧", "次卧", "bedroom")),
    ("living_room", ("客厅", "起居室", "living room", "living_room")),
    ("study", ("书房", "办公室", "study", "office")),
    ("kitchen", ("厨房", "kitchen")),
    ("bathroom", ("卫生间", "浴室", "洗手间", "bathroom")),
    ("balcony", ("阳台", "balcony")),
    ("entryway", ("玄关", "门口", "入户", "entryway", "hallway")),
)


def extract_memory_command(text: str) -> tuple[str, str, str] | None:
    """Detect explicit zero-LLM memory instructions like '记住：卧室空调保持26度'.

    Returns ``(kind, scope, clean_content)`` or ``None`` if *text* is a regular command.
    """
    raw = clean_text(text, 260).strip()
    if not raw:
        return None
    low = raw.lower()
    body = ""
    for pfx in _MEM_PREFIXES_ZH:
        if raw.startswith(pfx):
            body = raw[len(pfx) :].lstrip(" ：:,，")
            break
    if not body:
        for pfx in _MEM_PREFIXES_EN:
            if low.startswith(pfx):
                body = raw[len(pfx) :].lstrip(" :,")
                break
    if len(body) < 3:
        return None
    body_low = body.lower()
    kind = "feedback" if any(h in body_low for h in _FEEDBACK_HINTS) else "preference"
    scope = "global"
    for sc, words in _SCOPE_HINTS:
        if any(w in body_low for w in words):
            scope = sc
            break
    return kind, scope, clean_text(body, 240)


def extract_forget_command(text: str) -> str | None:
    """Detect explicit zero-LLM forget instructions like '忘记：卧室空调26度'."""
    raw = clean_text(text, 260).strip()
    if not raw:
        return None
    low = raw.lower()
    body = ""
    for pfx in _FORGET_PREFIXES_ZH:
        if raw.startswith(pfx):
            body = raw[len(pfx) :].lstrip(" ：:,，")
            break
    if not body:
        for pfx in _FORGET_PREFIXES_EN:
            if low.startswith(pfx):
                body = raw[len(pfx) :].lstrip(" :,")
                break
    if len(body) < 2:
        return None
    return clean_text(body, 240)


# ---------------------------------------------------------------------------
# 3. VisionMotionGate & Smart Crop
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class VisionGateConfig:
    diff_threshold: int = 18
    min_changed_ratio: float = 0.015
    grid_cols: int = 16
    grid_rows: int = 12
    tile_ratio_threshold: float = 0.08
    pad_ratio: float = 0.12
    min_crop_fraction: float = 0.25
    cooldown_s: float = 2.0


@dataclass(slots=True)
class SmartCropBox:
    x: int
    y: int
    width: int
    height: int
    norm_x: float
    norm_y: float
    norm_w: float
    norm_h: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "norm_x": self.norm_x,
            "norm_y": self.norm_y,
            "norm_w": self.norm_w,
            "norm_h": self.norm_h,
        }


@dataclass(slots=True)
class MotionGateDecision:
    triggered: bool
    reason: str
    motion_score: float
    changed_pixels: int
    total_pixels: int
    active_tiles: int
    crop: SmartCropBox | None = None


def analyze_luma_diff(
    prev: bytes | bytearray | memoryview,
    curr: bytes | bytearray | memoryview,
    width: int,
    height: int,
    cfg: VisionGateConfig | None = None,
) -> MotionGateDecision:
    """Stateless 8-bit luma frame-diff motion detector & Smart Crop bounding-box calculator."""
    c = cfg or VisionGateConfig()
    if width <= 0 or height <= 0:
        raise ValueError("width and height must be positive")
    total = width * height
    if len(prev) != total or len(curr) != total:
        raise ValueError(f"luma buffer length mismatch: expected {total}")

    if _NATIVE_ANALYZE_LUMA is not None:
        raw = _NATIVE_ANALYZE_LUMA(
            bytes(prev),
            bytes(curr),
            width,
            height,
            c.diff_threshold,
            c.min_changed_ratio,
            c.grid_cols,
            c.grid_rows,
            c.tile_ratio_threshold,
            c.pad_ratio,
            c.min_crop_fraction,
        )
        crop_d = raw.get("crop")
        crop = SmartCropBox(**crop_d) if isinstance(crop_d, Mapping) else None
        return MotionGateDecision(
            triggered=bool(raw["triggered"]),
            reason=str(raw["reason"]),
            motion_score=float(raw["motion_score"]),
            changed_pixels=int(raw["changed_pixels"]),
            total_pixels=int(raw["total_pixels"]),
            active_tiles=int(raw["active_tiles"]),
            crop=crop,
        )

    cols = max(1, min(int(c.grid_cols), width))
    rows = max(1, min(int(c.grid_rows), height))
    tile_changed = [0] * (cols * rows)
    tile_total = [0] * (cols * rows)
    changed_pixels = 0
    thresh = max(0, min(255, int(c.diff_threshold)))

    for y in range(height):
        ty = (y * rows) // height
        row_off = y * width
        ty_off = ty * cols
        for x in range(width):
            idx = row_off + x
            tidx = ty_off + (x * cols) // width
            tile_total[tidx] += 1
            if abs(prev[idx] - curr[idx]) >= thresh:
                changed_pixels += 1
                tile_changed[tidx] += 1

    motion_score = changed_pixels / total
    min_tx, min_ty = cols, rows
    max_tx, max_ty = 0, 0
    active_tiles = 0
    for ty in range(rows):
        for tx in range(cols):
            tidx = ty * cols + tx
            ratio = tile_changed[tidx] / max(1, tile_total[tidx])
            if ratio >= c.tile_ratio_threshold:
                active_tiles += 1
                if tx < min_tx:
                    min_tx = tx
                if ty < min_ty:
                    min_ty = ty
                if tx > max_tx:
                    max_tx = tx
                if ty > max_ty:
                    max_ty = ty

    triggered = motion_score >= c.min_changed_ratio and active_tiles > 0
    crop: SmartCropBox | None = None
    if active_tiles > 0:
        raw_x0 = (min_tx * width) // cols
        raw_y0 = (min_ty * height) // rows
        raw_x1 = min(width, ((max_tx + 1) * width + cols - 1) // cols)
        raw_y1 = min(height, ((max_ty + 1) * height + rows - 1) // rows)

        pad_x = int(width * max(0.0, min(0.5, c.pad_ratio)))
        pad_y = int(height * max(0.0, min(0.5, c.pad_ratio)))
        x0 = max(0, raw_x0 - pad_x)
        y0 = max(0, raw_y0 - pad_y)
        x1 = min(width, raw_x1 + pad_x)
        y1 = min(height, raw_y1 + pad_y)

        min_w = math.ceil(width * max(0.05, min(1.0, c.min_crop_fraction)))
        min_h = math.ceil(height * max(0.05, min(1.0, c.min_crop_fraction)))
        if x1 - x0 < min_w:
            need = min_w - (x1 - x0)
            x0 = max(0, x0 - need // 2)
            x1 = min(width, x0 + min_w)
            x0 = max(0, x1 - min_w)
        if y1 - y0 < min_h:
            need = min_h - (y1 - y0)
            y0 = max(0, y0 - need // 2)
            y1 = min(height, y0 + min_h)
            y0 = max(0, y1 - min_h)

        cw, ch = x1 - x0, y1 - y0
        crop = SmartCropBox(
            x=x0,
            y=y0,
            width=cw,
            height=ch,
            norm_x=x0 / width,
            norm_y=y0 / height,
            norm_w=cw / width,
            norm_h=ch / height,
        )

    return MotionGateDecision(
        triggered=triggered,
        reason="motion" if triggered else "below_threshold",
        motion_score=motion_score,
        changed_pixels=changed_pixels,
        total_pixels=total,
        active_tiles=active_tiles,
        crop=crop,
    )


class VisionMotionGate:
    """Stateful per-camera motion gate with cooldown."""

    __slots__ = ("_last_trigger_ts", "_prev_dims", "_prev_luma", "cfg")

    def __init__(self, cfg: VisionGateConfig | None = None) -> None:
        self.cfg = cfg or VisionGateConfig()
        self._prev_dims: tuple[int, int] | None = None
        self._prev_luma: bytes | None = None
        self._last_trigger_ts: float | None = None

    def reset(self) -> None:
        self._prev_dims = None
        self._prev_luma = None
        self._last_trigger_ts = None

    def push_frame(
        self,
        luma: bytes | bytearray | memoryview,
        width: int,
        height: int,
        ts_s: float | None = None,
    ) -> MotionGateDecision:
        total = width * height
        if width <= 0 or height <= 0 or len(luma) != total:
            raise ValueError("invalid luma frame size")
        now = time.monotonic() if ts_s is None else float(ts_s)
        frame = bytes(luma)
        if self._prev_dims != (width, height) or self._prev_luma is None:
            self._prev_dims = (width, height)
            self._prev_luma = frame
            return MotionGateDecision(
                triggered=False,
                reason="baseline",
                motion_score=0.0,
                changed_pixels=0,
                total_pixels=total,
                active_tiles=0,
                crop=None,
            )

        decision = analyze_luma_diff(self._prev_luma, frame, width, height, self.cfg)
        self._prev_luma = frame
        if decision.triggered:
            if (
                self._last_trigger_ts is not None
                and now - self._last_trigger_ts < max(0.0, self.cfg.cooldown_s)
            ):
                decision.triggered = False
                decision.reason = "cooldown"
                return decision
            self._last_trigger_ts = now
        return decision


__all__ = [
    "MEMORY_KINDS",
    "ActionLedger",
    "ActionLedgerEntry",
    "HomeMemoryStore",
    "HouseholdTaskEngine",
    "MotionGateDecision",
    "SmartCropBox",
    "VisionGateConfig",
    "VisionMotionGate",
    "analyze_luma_diff",
    "extract_forget_command",
    "extract_memory_command",
    "tokenize_terms",
]
