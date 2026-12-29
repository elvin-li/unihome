"""P201: a corrupted SEQ state file is moved aside and recovered like a missing file (F07 path)."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from unihome.transports.esphome_mesh.state import (
    _MAX_STATE_BYTES,
    CONTROLLER_RPL_DEFAULT,
    STARTUP_SEQ_STRIDE,
    MeshDeviceSpec,
    MeshStateStore,
)

NET_KEY = bytes([1]) * 16
APP_KEY = bytes([2]) * 16


def _boot(s: MeshStateStore) -> None:
    s.ensure_rpl_isolation(persist=False)
    s.apply_startup_stride(persist=False)


async def _seed(path: Path) -> bytes:
    s = MeshStateStore(
        path,
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={"d1": MeshDeviceSpec(did="d1", mac="AA:BB:CC:11:22:33", pri_address=0x0010)},
    )
    _boot(s)
    await s.ensure_seq_reserved(5, fsync=True)
    for _ in range(5):
        s.next_seq(1)
    await s.flush(fsync=True)
    s.save_meta(fsync=True)
    assert s.unicast_address == CONTROLLER_RPL_DEFAULT
    return path.read_bytes()


def _corruptions(good: bytes) -> dict[str, bytes]:
    doc = json.loads(good)
    bad_seq = dict(doc, seq="x")
    bad_unicast = dict(doc, unicast_address=0x9000)
    bad_iv = dict(doc, iv_index=-1)
    return {
        "empty": b"",
        "truncated": good[: len(good) // 2],
        "bad_json": b"{",
        "not_object": b"[1, 2]",
        "bad_seq": json.dumps(bad_seq).encode(),
        "bad_unicast": json.dumps(bad_unicast).encode(),
        "bad_iv": json.dumps(bad_iv).encode(),
        "oversize": b" " * (_MAX_STATE_BYTES + 1),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    ["empty", "truncated", "bad_json", "not_object", "bad_seq", "bad_unicast", "bad_iv", "oversize"],
)
async def test_corrupted_seq_file_quarantined_and_recovered(
    tmp_path: Path, kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "mesh.json"
    good = await _seed(path)
    bad = _corruptions(good)[kind]
    path.write_bytes(bad)

    with caplog.at_level(logging.WARNING, logger="unihome.transports.esphome_mesh.state"):
        s = MeshStateStore(path, net_key=NET_KEY, app_key=APP_KEY)
        _boot(s)

    assert s.seq_corrupted is False
    # Evidence preserved byte-for-byte.
    corrupt = list(tmp_path.glob("mesh.json.corrupt-*"))
    assert len(corrupt) == 1
    assert corrupt[0].read_bytes() == bad
    assert any("corrupt" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)
    # Known network: controller unicast rotated, SEQ restarts at 1 on the fresh source address.
    assert "d1" in s.devices
    assert s.unicast_address != CONTROLLER_RPL_DEFAULT
    assert s.unicast_address not in s._used_unicast_locked()
    assert s.seq == 1
    await s.ensure_seq_reserved(1, fsync=True)
    assert s.seq_available is True
    assert s.next_seq(1) == 1
    await s.flush(fsync=True)
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["unicast_address"] == s.unicast_address

    # Normal restart afterwards keeps the rotated address and only strides SEQ.
    rotated = s.unicast_address
    again = MeshStateStore(path, net_key=NET_KEY, app_key=APP_KEY)
    _boot(again)
    assert again.unicast_address == rotated
    assert again.seq > 1
    assert len(list(tmp_path.glob("mesh.json.corrupt-*"))) == 1


@pytest.mark.asyncio
async def test_valid_seq_file_not_quarantined(tmp_path: Path) -> None:
    path = tmp_path / "mesh.json"
    good = await _seed(path)
    before = json.loads(good)["seq"]
    s = MeshStateStore(path, net_key=NET_KEY, app_key=APP_KEY)
    _boot(s)
    assert s.seq_corrupted is False
    assert s.unicast_address == CONTROLLER_RPL_DEFAULT
    assert s.seq >= before + STARTUP_SEQ_STRIDE - 1
    assert list(tmp_path.glob("*.corrupt-*")) == []


@pytest.mark.asyncio
async def test_quarantine_failure_keeps_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "mesh.json"
    await _seed(path)
    path.write_bytes(b"{")
    monkeypatch.setattr(MeshStateStore, "_quarantine_corrupt_seq_file", lambda self: None)
    s = MeshStateStore(path, net_key=NET_KEY, app_key=APP_KEY)
    _boot(s)
    assert s.seq_corrupted is True
    assert s.seq_available is False
    assert path.read_bytes() == b"{"
    with pytest.raises(RuntimeError):
        s.next_seq()
