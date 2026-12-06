"""R9 L8: each SGCC sync closes the SGCCApi it created, also when the sync fails."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.ecosystems.sgcc_hub import SgccHub
from unihome.platforms.sgcc import ApiError

CFG = {"enabled": True, "account": "13800009999", "password": "pw", "daily_budget": 5, "fresh_hours": 2}


class _Api:
    cooldown_until = 7.0
    instances: list[_Api] = []
    fail = False
    close_raises = False

    def __init__(self, **kw: Any) -> None:
        self.closed = 0
        _Api.instances.append(self)

    def connect(self) -> None:
        if _Api.fail:
            raise ApiError("down", "x")

    def accounts(self) -> list[dict[str, Any]]:
        return []

    def close(self) -> None:
        self.closed += 1
        if _Api.close_raises:
            raise RuntimeError("close failed")


@pytest.fixture(autouse=True)
def _reset() -> None:
    _Api.instances = []
    _Api.fail = False
    _Api.close_raises = False


def _hub(tmp_path: Path) -> SgccHub:
    rt = SimpleNamespace(option=lambda k: CFG if k == "sgcc" else {})
    return SgccHub(SimpleNamespace(config=None), rt, data_dir=tmp_path, api_factory=_Api)


def test_sync_closes_its_api_after_success(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    assert hub._sync_blocking(CFG) == []
    assert [a.closed for a in _Api.instances] == [1]
    assert hub.cooldown_until == 7.0


def test_sync_closes_its_api_after_a_failure(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    _Api.fail = True
    with pytest.raises(ApiError):
        hub._sync_blocking(CFG)
    assert [a.closed for a in _Api.instances] == [1]
    assert hub.cooldown_until == 7.0


def test_a_failing_close_does_not_hide_the_sync_result(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    _Api.close_raises = True
    assert hub._sync_blocking(CFG) == []
    _Api.fail = True
    with pytest.raises(ApiError):
        hub._sync_blocking(CFG)
