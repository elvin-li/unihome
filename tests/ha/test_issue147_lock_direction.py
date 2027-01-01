"""Regression coverage for issue #147 lock direction events."""
from __future__ import annotations

import pytest

from custom_components.unihome.event import event_types, resolve_event_type
from unihome.ble import catalog as ble_catalog
from unihome.core.entities import Platform
from unihome.core.types import Event
from unihome.transports.gateway_root.converters import catalog

MODEL = "xiaomi.lock.b03"
LOCK_EVENT = (2, 1020)
METHODS = {
    1: "smart_device_unlock",
    2: "fingerprint_unlock",
    3: "password_unlock",
    4: "nfc_unlock",
    5: "physical_Key_unlock",
    6: "one_time_password_unlock",
    7: "periodic_password_unlock",
    8: "emergency_override_unlock",
    9: "button_inside_unlock",
    10: "vein_recognition_unlock",
}
ACTIONS = {
    1: "lock",
    2: "unlock",
    3: "internal_lock",
    4: "internal_unlock",
    5: "child_lock_on",
    6: "child_lock_off",
    7: "away_mode_on",
    8: "away_mode_off",
    9: "close_the_door",
    10: "child_lock_inside_on",
    11: "child_lock_inside_off",
}


def _action_desc():
    return next(
        desc
        for desc in ble_catalog.ble_entities(MODEL)
        if desc.platform is Platform.EVENT and desc.key == "action"
    )


def _event(*args: tuple[int, int]) -> Event:
    return Event(
        "lock-147",
        *LOCK_EVENT,
        [{"piid": piid, "value": value} for piid, value in args],
    )


def test_issue147_catalog_matches_xiaomi_b03_public_wire_semantics() -> None:
    profile = catalog.profile(MODEL)
    assert profile is not None
    maps = {
        (conv.attr, conv.mi): conv.params["map"]
        for conv in profile.spec
        if isinstance(conv.params.get("map"), dict)
    }
    assert maps[("action", "2.e.1020.p.2")] == METHODS
    assert maps[("position", "2.e.1020.p.5")] == {1: "indoor", 2: "outdoor"}
    assert maps[("action", "2.e.1020.p.6")] == ACTIONS


def test_issue147_event_metadata_exposes_directional_unlock_types() -> None:
    desc = _action_desc()
    assert {"unlock", "unlock_inside", "unlock_outside"} <= set(event_types(desc))
    assert desc.options["translation_key"] == "lock_action"
    assert desc.options["directional_event_maps"]["2.1020"] == {
        "action_arg": 6,
        "action_value": 2,
        "position_arg": 5,
        "position_map": {1: "unlock_inside", 2: "unlock_outside"},
        "fallback": "unlock",
    }


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize(
    ("position", "expected"),
    [(1, "unlock_inside"), (2, "unlock_outside")],
)
def test_issue147_known_methods_preserve_direction(method: int, position: int, expected: str) -> None:
    assert resolve_event_type(_action_desc(), _event((2, method), (5, position), (6, 2))) == expected


@pytest.mark.parametrize(("action", "expected"), ACTIONS.items())
def test_issue147_known_lock_actions(action: int, expected: str) -> None:
    desc = _action_desc()
    position = 1 if action == 2 else 2
    resolved = resolve_event_type(desc, _event((2, 10), (5, position), (6, action)))
    assert resolved == ("unlock_inside" if action == 2 else expected)


@pytest.mark.parametrize("args", [((6, 2),), ((5, 3), (6, 2)), ((5, 99), (6, 2))])
def test_issue147_unknown_or_missing_position_keeps_generic_unlock(
    args: tuple[tuple[int, int], ...],
) -> None:
    assert resolve_event_type(_action_desc(), _event(*args)) == "unlock"


def test_issue147_unknown_values_do_not_invent_semantics() -> None:
    desc = _action_desc()
    assert resolve_event_type(desc, _event((2, 99), (5, 1), (6, 2))) == "unlock_inside"
    assert resolve_event_type(desc, _event((2, 10), (5, 1), (6, 99))) is None
