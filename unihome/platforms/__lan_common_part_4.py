# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if '_lan_common' == '__init__' else _il.import_module('._lan_common', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

@dataclass(slots=True)
class ManagedLanDevice:
    """Runtime state envelope for one polled/pushed LAN device."""

    info: DeviceInfo
    values: dict[tuple[int, int], Any] = field(default_factory=dict)
    pending: dict[tuple[int, int], tuple[Any, float]] = field(default_factory=dict)
    online: bool | None = None
    timer: asyncio.TimerHandle | None = None
    readback_timer: asyncio.TimerHandle | None = None
    fail_streak: int = 0
    next_poll_at: float = 0.0
    idle_polls: int = 0
    last_activity_at: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)
    poll_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    def shown(self, prop: tuple[int, int]) -> Any:
        pend = self.pending.get(prop)
        return pend[0] if pend is not None else self.values.get(prop)
