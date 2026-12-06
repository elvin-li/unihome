"""AI errors stay out of the HA log (user, 2026-12-03: ha日志先不写吧)."""
from __future__ import annotations

import logging

from custom_components.unihome.ws import ai as websocket_ai


class _Conn:
    def __init__(self) -> None:
        self.errors: list[tuple] = []

    def send_error(self, *args) -> None:
        self.errors.append(args)


def test_a_failed_ai_command_logs_nothing_above_debug(caplog):
    caplog.set_level(logging.DEBUG, logger=websocket_ai._LOG.name)
    conn = _Conn()
    websocket_ai._fail(conn, {"id": 7, "type": "unihome/ai_plan"}, RuntimeError("boom"))
    assert conn.errors == [(7, "failed", "failed: RuntimeError")]
    assert [r.levelno for r in caplog.records if r.name == websocket_ai._LOG.name] == [logging.DEBUG]
