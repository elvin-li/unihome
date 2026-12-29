"""F07: a missing SEQ state file on an existing Mesh network must rotate the controller unicast."""
from __future__ import annotations

from pathlib import Path

import pytest

from unihome.transports.esphome_mesh.state import (
    CONTROLLER_RPL_DEFAULT,
    STARTUP_SEQ_STRIDE,
    MeshDeviceSpec,
    MeshStateStore,
)

NET_KEY = bytes([1]) * 16
APP_KEY = bytes([2]) * 16


def _dev(did: str = "d1", addr: int = 0x0010) -> MeshDeviceSpec:
    return MeshDeviceSpec(did=did, mac="AA:BB:CC:11:22:33", pri_address=addr)


def _boot(s: MeshStateStore) -> None:
    s.ensure_rpl_isolation(persist=False)
    s.apply_startup_stride(persist=False)


async def _seed(path: Path, *, devices: bool = True) -> MeshStateStore:
    s = MeshStateStore(
        path,
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={"d1": _dev()} if devices else None,
    )
    _boot(s)
    await s.ensure_seq_reserved(5, fsync=True)
    for _ in range(5):
        s.next_seq(1)
    await s.flush(fsync=True)
    s.save_meta(fsync=True)
    return s


@pytest.mark.asyncio
async def test_missing_seq_file_with_known_devices_rotates_unicast(tmp_path: Path) -> None:
    path = tmp_path / "mesh.json"
    await _seed(path)
    assert path.exists() and (tmp_path / "mesh.meta.json").exists()
    path.unlink()

    s = MeshStateStore(path, net_key=NET_KEY, app_key=APP_KEY)
    assert "d1" in s.devices
    _boot(s)
    assert s.unicast_address != CONTROLLER_RPL_DEFAULT
    assert 0x7E00 <= s.unicast_address <= 0x7EEE
    assert s.unicast_address not in s._used_unicast_locked()
    assert s.seq == 1
    await s.flush(fsync=True)

    # The rotated address is now persisted: a normal restart keeps it and only strides SEQ.
    again = MeshStateStore(path, net_key=NET_KEY, app_key=APP_KEY)
    rotated = s.unicast_address
    _boot(again)
    assert again.unicast_address == rotated
    assert again.seq > 1


@pytest.mark.asyncio
async def test_missing_both_files_devices_from_key_provider_rotates(tmp_path: Path) -> None:
    path = tmp_path / "mesh.json"
    s = MeshStateStore(path, auto_load=False)
    s.load()
    # Keys and devices arrive later (cloud key provider), before the first RPL check.
    s.net_key, s.app_key = NET_KEY, APP_KEY
    s.devices["d1"] = _dev()
    _boot(s)
    assert s.unicast_address != CONTROLLER_RPL_DEFAULT
    assert s.seq == 1
    # Only one rotation per missing-file event.
    addr = s.unicast_address
    s.ensure_rpl_isolation(persist=False)
    assert s.unicast_address == addr


@pytest.mark.asyncio
async def test_existing_seq_file_never_rotates(tmp_path: Path) -> None:
    path = tmp_path / "mesh.json"
    seeded = await _seed(path)
    before_seq = seeded.seq
    s = MeshStateStore(path, net_key=NET_KEY, app_key=APP_KEY)
    _boot(s)
    assert s.unicast_address == CONTROLLER_RPL_DEFAULT
    assert s.seq >= before_seq + STARTUP_SEQ_STRIDE - 1


@pytest.mark.asyncio
async def test_fresh_install_without_devices_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "mesh.json"
    s = MeshStateStore(path, net_key=NET_KEY, app_key=APP_KEY, auto_load=False)
    s.load()
    _boot(s)
    assert s.unicast_address == CONTROLLER_RPL_DEFAULT
    assert s.seq == 1 + STARTUP_SEQ_STRIDE
