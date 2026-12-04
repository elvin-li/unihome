"""Same inputs, same outputs as before the dedup lane (golden data from lane base a84d586).

``KNOWN`` lists the only cases where the output differs on purpose; each says why.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from . import golden_cases as G

GOLDEN = Path(__file__).parent / "golden"
WRITE = os.environ.get("UNIHOME_GOLDEN_WRITE")

_TRUNC = ("truncated PUBLISH body: the old parser raised struct.error or returned a silently cut "
          "topic/payload; the shared parser raises MqttError and every receive loop drops the packet")
# (group, regex over the diff path) -> reason. Paths are "/key/index/..." into a group's result;
# the index ranges below are exactly the malformed-body cases built by golden_cases._short_bodies().
_MIIO_64BIT = ("miio header bytes 4..12 now encode/decode full 64-bit (>Q) DIDs instead of "
                "truncating to 32 bits")
KNOWN: dict[tuple[str, str], str] = {
    ("cloud_codec", r"/decode/(?:[5-9]|[1-4]\d)"): _TRUNC,
    ("daemon_codec", r"/parse/(?:1[2-9]|[2-5]\d)"): _TRUNC,
    ("jsonhelpers", r"/xhub_state/\d+/event_args"): "StateUpdate carries event_args for xiaomihub Mesh event arguments",
    ("units", r"/other/[0-7]"): "W/kW/Wh/kWh now match in any letter case (Watt, Kwh, WH ...); "
                                "every spelling of the old table maps as before",
    ("miio", r"/frames/2"): _MIIO_64BIT,
    ("miio", r"/parse_hello/3/did"): _MIIO_64BIT,
    ("miio", r"/probe_reply/2"): _MIIO_64BIT,
}


def _known(group: str) -> dict[str, str]:
    return {p: r for (g, p), r in KNOWN.items() if g == group}


def _is_known(diff: str, patterns) -> bool:
    path = diff.split(":", 1)[0]
    return any(re.fullmatch(p + r"(?:/.*)?", path) for p in patterns)


def _diff(old, new, path="") -> list[str]:
    if isinstance(old, dict) and isinstance(new, dict):
        if set(old) == {"raises"} and set(new) == {"raises"}:
            missing = set(old["raises"]) - set(new["raises"])
            return [f"{path}: no longer caught by {sorted(missing)}"] if missing else []
        out = [f"{path}/{k}: missing" for k in old if k not in new]
        out += [f"{path}/{k}: new key" for k in new if k not in old]
        for k in old:
            if k in new:
                out += _diff(old[k], new[k], f"{path}/{k}")
        return out
    if isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            return [f"{path}: length {len(old)} -> {len(new)}"]
        out = []
        for i, (a, b) in enumerate(zip(old, new)):
            out += _diff(a, b, f"{path}/{i}")
        return out
    return [] if old == new else [f"{path}: {old!r} -> {new!r}"]


@pytest.mark.parametrize("group", sorted(G.GROUPS))
async def test_golden(group):
    got = json.loads(json.dumps(await G.run(group), default=repr))
    if WRITE:
        Path(WRITE).mkdir(parents=True, exist_ok=True)
        (Path(WRITE) / f"{group}.json").write_text(json.dumps(got, indent=1, ensure_ascii=False, sort_keys=True))
        return
    old = json.loads((GOLDEN / f"{group}.json").read_text())
    known = _known(group)
    all_diffs = _diff(old, got)
    diffs = [d for d in all_diffs if not _is_known(d, known)]
    assert not diffs, "\n".join(diffs[:40])
    for p in known:   # a documented difference that went away is a stale entry
        assert any(_is_known(d, [p]) for d in all_diffs), f"KNOWN entry {p} no longer differs"
