"""Tests for cross-chat collaboration ledger, ownership matrix, and peer scanner."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

from scripts.collab_hub import (
    OWNERSHIP_MATRIX,
    hub_status,
    init_hub,
    main,
    publish_finding,
    pull_findings,
    scan_peers,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def test_ownership_matrix_covers_five_chats_without_upstream_collision() -> None:
    upstreams = [spec["upstream"] for spec in OWNERSHIP_MATRIX.values()]
    assert len(upstreams) == 5
    assert len(set(upstreams)) == 5
    assert "ble_sig_mesh" in OWNERSHIP_MATRIX
    assert "multibrand_wifi_lan_and_ha_panel" in OWNERSHIP_MATRIX


def test_init_publish_pull_ack_and_dedup(tmp_path: Path) -> None:
    hub_dir = tmp_path / ".collab"
    init_info = init_hub(hub_dir)
    assert Path(init_info["matrix"]).exists()

    rec1 = publish_finding(
        hub_dir,
        source="esphome-xiaomi-mesh",
        component="ble_sig_mesh",
        kind="perf",
        title="Cache AES-ECB cipher objects per key",
        summary="Reuse AES-128-ECB cipher contexts via LRU cache key isolated per NetKey.",
        files=["xiaomi_mesh/mesh_crypto.py"],
        targets=("unihome", "xiaomihub"),
        dedup_key="mesh-ecb-lru",
    )
    assert rec1["seq"] == 1

    dup = publish_finding(
        hub_dir,
        source="esphome-xiaomi-mesh",
        component="ble_sig_mesh",
        kind="perf",
        title="Duplicate",
        summary="Ignored",
        dedup_key="mesh-ecb-lru",
    )
    assert dup["seq"] == 1

    rec2 = publish_finding(
        hub_dir,
        source="unihome",
        component="multibrand_wifi_lan_and_ha_panel",
        kind="protocol",
        title="Five native LAN lighting/plug brands",
        summary="TP-Link, Shelly, Yeelight, WiZ, and Hue use pure stdlib/aiohttp/cryptography.",
        targets=("all",),
    )
    assert rec2["seq"] == 2

    # Unihome sees seq 1 (targeting unihome) and omits seq 2 (self-authored).
    for_unihome = pull_findings(hub_dir, consumer="unihome", ack=True)
    assert [r["seq"] for r in for_unihome] == [1]

    # Cursor updated after ack=True, so second pull returns empty.
    assert pull_findings(hub_dir, consumer="unihome", ack=False) == []

    # Haier only receives target="all" (seq 2).
    for_haier = pull_findings(hub_dir, consumer="haier", ack=False)
    assert [r["seq"] for r in for_haier] == [2]


def test_scan_peers_and_cli_roundtrip(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "peer_repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "mod.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "mod.py")
    _git(repo, "commit", "-m", "initial")
    (repo / "mod.py").write_text("x = 2\n", encoding="utf-8")

    hub_dir = tmp_path / ".collab"
    init_hub(hub_dir)
    snaps = scan_peers(hub_dir, repos={"zhonghong-local": repo}, publish_new=True)
    assert len(snaps) == 1
    assert snaps[0].exists is True
    assert snaps[0].modified_files == ("mod.py",)

    pulled = pull_findings(hub_dir, consumer="unihome")
    assert len(pulled) == 1
    assert "mod.py" in pulled[0]["files"]

    status = hub_status(hub_dir, repos={"zhonghong-local": repo, "missing": tmp_path / "nope"})
    assert status["total_findings"] == 1
    assert status["unread_by_project"]["zhonghong-local"] == 0

    assert main(["--root", str(hub_dir), "status"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["total_findings"] == 1
