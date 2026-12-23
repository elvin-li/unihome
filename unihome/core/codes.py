"""Code tables shared across layers (router, transports, decoders). Data only, no imports.

Re-exported by the transport and router modules.
"""
from __future__ import annotations

from types import MappingProxyType

# MIoT error codes meaning this path cannot support / map the target (not "unreachable")
UNSUPPORTED_CODES = frozenset({-4003, -4004, -32601, -4001})
# Xiaomi Cloud MIoT-Spec-v2 unsupported / invalid-IID codes (-704220008 Invalid IID,
# -704040003 Service/Property/Action not exist, -704220035 Property op unsupported)
CLOUD_UNSUPPORTED_CODES = frozenset({-704220008, -704040003, -704220035})
# the same for an action, plus two cloud codes
ACTION_UNSUPPORTED_CODES = UNSUPPORTED_CODES | frozenset({-704042011, -704083036})
# an action reply that leaves open whether the action ran
ACTION_AMBIGUOUS_CODES = frozenset({-10006, -4020, -704220043, -704030013, -704040002, -705201013})

# MiBeacon / lumi lock event: action byte -> name
LOCK_ACTIONS: MappingProxyType[int, str] = MappingProxyType({
    0: "unlock_outside", 1: "lock", 2: "anti_lock_on", 3: "anti_lock_off",
    4: "unlock_inside", 5: "lock_inside", 6: "child_lock_on", 7: "child_lock_off",
    8: "lock_outside", 15: "abnormal",
})

# Xiaomi cloud regions (the HA integration offers the same list in its login form)
CLOUD_REGIONS: tuple[str, ...] = ("cn", "de", "sg", "us", "ru", "i2")
