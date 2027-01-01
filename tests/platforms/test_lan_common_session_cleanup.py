from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from unihome.core.bus import EventBus
from unihome.platforms import _lan_common
from unihome.platforms._lan_common import BaseLanPlatformTransport, LanHttpSessionMixin


class _FakeSession:
    def __init__(self, *, fail_close: BaseException | None = None, block_close: asyncio.Event | None = None) -> None:
        self.closed = False
        self.close_calls = 0
        self._fail_close = fail_close
        self._block_close = block_close

    async def close(self) -> None:
        self.close_calls += 1
        if self._block_close is not None:
            self._block_close.set()
            await asyncio.Future()
        if self._fail_close is not None:
            raise self._fail_close
        self.closed = True


@pytest.mark.asyncio
async def test_lan_http_session_mixin_close_clears_session_on_error() -> None:
    class _Client(LanHttpSessionMixin):
        def __init__(self, sess: _FakeSession) -> None:
            self._session = sess
            self._owns_session = True
            self.cfg = SimpleNamespace(timeout=3.0)

    sess = _FakeSession(fail_close=RuntimeError("close boom"))
    cli = _Client(sess)
    with pytest.raises(RuntimeError, match="close boom"):
        await cli.close()

    assert cli._session is None
    assert sess.close_calls == 1
    # Second close is a clean no-op instead of double-closing.
    await cli.close()
    assert sess.close_calls == 1


@pytest.mark.asyncio
async def test_attach_owned_http_session_closes_session_when_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    created_sessions: list[_FakeSession] = []

    def _fake_make_session(*, timeout: float = 5.0) -> _FakeSession:
        assert timeout >= 0.5
        s = _FakeSession()
        created_sessions.append(s)
        return s

    monkeypatch.setattr(_lan_common, "make_lan_http_session", _fake_make_session)

    transport = BaseLanPlatformTransport(EventBus(), instance_id="test:lan")
    close_entered = asyncio.Event()
    c1 = SimpleNamespace(_session=None, _owns_session=False)
    c2 = SimpleNamespace(_session=_FakeSession(block_close=close_entered), _owns_session=True)

    task = asyncio.create_task(transport._attach_owned_http_session([(c1, 2.0), (c2, 3.0)]))
    await asyncio.wait_for(close_entered.wait(), timeout=1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(created_sessions) == 1
    assert created_sessions[0].closed is True
    assert transport._owned_session is None
    assert c1._session is None
