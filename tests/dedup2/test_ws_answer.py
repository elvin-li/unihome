"""ws_migration._answer: the shared result / error mapping of the migration commands."""

from __future__ import annotations

import logging

import pytest


class _Conn:
    def __init__(self):
        self.results, self.errors = [], []

    def send_result(self, mid, res):
        self.results.append((mid, res))

    def send_error(self, mid, code, text):
        self.errors.append((mid, code, text))


class _Coded(ValueError):
    code = "stale_plan"


async def _ok():
    return {"ok": 1}


def _raiser(exc):
    async def _work():
        raise exc

    return _work


async def test_answer_sends_result():
    from custom_components.unihome.ws.migration import _answer

    c = _Conn()
    await _answer(c, {"id": 7}, _ok, ((ValueError, "x"),))
    assert c.results == [(7, {"ok": 1})] and c.errors == []


async def test_answer_maps_errors_in_order_and_uses_own_code():
    from custom_components.unihome.ws.migration import _answer

    errors = ((_Coded, None), (ValueError, "generic"))
    c = _Conn()
    await _answer(c, {"id": 1}, _raiser(_Coded("moved")), errors)
    await _answer(c, {"id": 2}, _raiser(ValueError("bad")), errors)
    assert c.errors == [(1, "stale_plan", "moved"), (2, "generic", "bad")]
    assert c.results == []


async def test_answer_unmatched_goes_to_fail_or_raises(caplog):
    from custom_components.unihome.ws.migration import _answer

    c = _Conn()
    with caplog.at_level(logging.WARNING):
        await _answer(c, {"id": 3, "type": "unihome/x"}, _raiser(KeyError("k")), ((ValueError, "v"),))
    assert c.errors == [(3, "failed", "failed: KeyError")]
    assert [r.name for r in caplog.records] == ["custom_components.unihome.ws"]
    with pytest.raises(KeyError):
        await _answer(c, {"id": 4}, _raiser(KeyError("k")), ((ValueError, "v"),), catch_all=False)
    assert len(c.errors) == 1 and c.results == []
