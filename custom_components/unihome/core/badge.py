"""Per-device path badge for the panel: "local" or "cloud", and why.

The panel shows one small badge per device card. Its hover text comes from the
router's ``explain(did)`` when the router offers it (lane route); otherwise it
is derived from the router snapshot row that ``device_payload`` already has.
Pure functions, no I/O, safe in a websocket handler.
"""
from __future__ import annotations

from typing import Any

CLOUD_KINDS = frozenset({"cloud_mqtt", "cloud_http"})


def locality(kind: str | None) -> str:
    """``local`` / ``cloud`` / ``none`` for a transport kind string."""
    if not kind:
        return "none"
    k = kind if type(kind) is str else str(kind)
    return "cloud" if k in CLOUD_KINDS else "local"


def _name(item: Any) -> str | None:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        v = item.get("path") or item.get("name")
        return str(v) if v else None
    return None


def _reason_text(why: Any, lang: str = "en") -> str | None:
    if isinstance(why, dict):
        lang_s = lang if type(lang) is str else str(lang or "")
        is_zh = lang_s.lower().startswith("zh")
        text = (why.get("text_zh") or why.get("text_en")) if is_zh else (why.get("text_en") or why.get("text_zh"))
        if text is None:
            text = why.get("code")
        return str(text)[:300] if text else None
    if isinstance(why, (list, tuple)):
        joined = "; ".join(str(x) for x in why if x)
        return joined[:300] if joined else None
    return str(why)[:300] if why else None


def normalize_explain(raw: Any, *, lang: str = "en") -> dict[str, Any] | None:
    """Accept the shapes ``Router.explain(did)`` may return.

    * ``{"order": [name | {"path"/"name", ...}], "why"/"reason": str | dict, ...}``
      (optionally ``"ops": {op: {...same...}}``; ``read`` is used for the badge)
    * ``[{"path": name, "why": str}, ...]`` (chosen first)
    * ``str`` (only a reason)

    Returns ``{"order": [names], "why": str | None}`` or ``None``.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        return {"order": [], "why": raw[:300] or None}
    if isinstance(raw, (list, tuple)):
        order = [n for n in (_name(x) for x in raw) if n]
        why = None
        if raw and isinstance(raw[0], dict):
            why = raw[0].get("why") or raw[0].get("reason")
        return {"order": order, "why": _reason_text(why, lang)}
    if isinstance(raw, dict):
        body = raw
        ops = raw.get("ops")
        if not raw.get("order") and isinstance(ops, dict):
            body = ops.get("read") or ops.get("write") or next(iter(ops.values()), {}) or {}
            if not isinstance(body, dict):
                body = {}
        order = [n for n in (_name(x) for x in (body.get("order") or [])) if n]
        why = body.get("why") or body.get("reason") or raw.get("why") or raw.get("reason")
        return {"order": order, "why": _reason_text(why, lang)}
    return None


def route_badge(row: dict[str, Any], explain: Any = None, *, lang: str = "en") -> dict[str, Any]:
    """Badge for one ``unihome/devices`` row.

    ``{"locality": "local"|"cloud"|"none", "code": str,
       "why": router text | None, "order": [path names], "p50_ms": float | None}``
    """
    kinds = {p.get("name"): p.get("kind") for p in row.get("paths") or [] if isinstance(p, dict)}
    path, kind = row.get("path"), row.get("kind")
    ex = normalize_explain(explain, lang=lang)
    order = ex["order"] if ex and ex["order"] else (
        [path] + [f for f in row.get("fallbacks") or () if f != path] if path else [])
    if ex and ex["order"] and ex["order"][0] != path and ex["order"][0] in kinds:
        path = ex["order"][0]
        kind = kinds.get(path) or kind
    if not kind and path:
        kind = kinds.get(path)
    out: dict[str, Any] = {"locality": locality(kind) if path else "none", "order": order,
                           "why": ex["why"] if ex else None, "p50_ms": row.get("p50_ms")}
    if not path:
        code = "no_path"
    elif row.get("pinned") and row.get("pinned") == path:
        code = "pinned"
    elif row.get("circuit") in ("open", "half_open"):
        code = "circuit_open"
    elif out["locality"] == "cloud" and any(
            locality(k) == "local" for n, k in kinds.items() if n != path):
        code = "local_down"
    elif len(kinds) <= 1 and len(order) <= 1:
        code = "only_path"
    else:
        code = "best"
    if out["why"] and code == "best":
        code = "router"
    out["code"] = code
    return out
