"""Regression tests for cross-path event identity and reconnect replay guards."""
from __future__ import annotations

from custom_components.unihome.core.supervisor import EVENT_TTL_S, EventGate
from unihome.core.types import Event, TransportKind


class _Watch:
    @staticmethod
    def replay_bound(_kind: str) -> None:
        return None


class _OnePassArgs(list):
    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.iterations = 0

    def __iter__(self):
        self.iterations += 1
        if self.iterations > 1:
            raise AssertionError("replayed events must not rebuild their argument signature")
        return super().__iter__()


def test_source_timestamp_replay_skips_argument_signature_allocation() -> None:
    gate = EventGate(_Watch(), lambda: 100.0)  # type: ignore[arg-type]
    assert gate.admit(
        Event(
            "button.fast",
            2,
            1,
            [{"value": "single", "source_ts": 1000}],
            source=TransportKind.XIAOMIHUB,
        )
    )
    replay_args = _OnePassArgs([{"value": "single", "source_ts": 1000}])

    assert not gate.admit(
        Event("button.fast", 2, 1, replay_args, source=TransportKind.XIAOMIHUB)
    )
    assert replay_args.iterations == 1
    assert gate.dropped["replay"] == 1


def test_source_timestamp_watermark_survives_short_identity_cache() -> None:
    now = [100.0]
    gate = EventGate(_Watch(), lambda: now[0])  # type: ignore[arg-type]
    first = Event(
        "button.1",
        2,
        1,
        [{"value": "single", "source_ts": 1_700_000_100}],
        source=TransportKind.XIAOMIHUB,
        origin="hub-a",
    )
    assert gate.admit(first)

    # The native/Python short identity cache may age out, but an old retained
    # event still cannot become new merely because it was received later.
    now[0] += EVENT_TTL_S + 1.0
    replay = Event(
        "button.1",
        2,
        1,
        [{"value": "single", "source_ts": 1_700_000_100}],
        source=TransportKind.XIAOMIHUB,
        origin="hub-a",
    )
    assert not gate.admit(replay)
    assert gate.dropped["replay"] == 1

    fresh = Event(
        "button.1",
        2,
        1,
        [{"value": "single", "source_ts": 1_700_000_101}],
        source=TransportKind.XIAOMIHUB,
        origin="hub-a",
    )
    assert gate.admit(fresh)


def test_unidentified_cross_path_dedup_is_short_not_two_point_five_seconds() -> None:
    now = [50.0]
    gate = EventGate(_Watch(), lambda: now[0])  # type: ignore[arg-type]
    assert gate.admit(
        Event("button.2", 2, 1, [{"button_action": "single"}], source=TransportKind.GATEWAY_ROOT, origin="gw-a")
    )

    # Near-simultaneous copies over another path are one physical event even
    # when their semantic aliases differ.
    now[0] += 0.1
    assert not gate.admit(
        Event("button.2", 2, 1, [{"button_action": "click"}], source=TransportKind.XIAOMIHUB, origin="hub-a")
    )

    # A deliberate second press after the radio twin window is admitted. The
    # old 2.5 s semantic-only window incorrectly dropped this press.
    now[0] += 0.5
    assert gate.admit(
        Event("button.2", 2, 1, [{"button_action": "single"}], source=TransportKind.XIAOMIHUB, origin="hub-a")
    )
