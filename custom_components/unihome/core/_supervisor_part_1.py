# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import supervisor as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


_LOG = logging.getLogger(__name__)
_LOCAL_DIRECT_KINDS = frozenset({"miio_lan", "central_mips", "gateway_root", "xiaomihub"})
_SLEEPY_PROTOCOLS = frozenset({"ble", "bt"})
_MAINS_ACTUATOR_SERVICES = frozenset({
    "switch", "light", "outlet", "curtain", "fan", "air-conditioner",
    "thermostat", "heater", "humidifier", "dehumidifier", "air-purifier",
    "airer", "vacuum", "water-heater", "kettle", "cooker", "washer",
    "dishwasher", "oven", "microwave", "motor-controller", "valve",
})
_SLEEPY_MODEL_TOKENS = SLEEPY_MODEL_TOKENS
_SLEEPY_URN_TOKENS = SLEEPY_URN_TOKENS
_SLEEPY_SPEC_SERVICES = frozenset({
    "lock", "video-doorbell", "doorbell", "magnet-sensor", "motion-sensor",
    "water-leak", "water-leak-sensor", "submersion-sensor", "smoke-sensor",
    "temperature-humidity-sensor",
})
_ZIGBEE_SLEEPY_MODELS = ZIGBEE_SLEEPY_MODELS
_ZIGBEE_SLEEPY_URNS = (":lock:", ":video-doorbell:", ":doorbell:", ":cateye:")
_ZIGBEE_SLEEPY_SVCS = frozenset({"lock", "video-doorbell", "doorbell"})
def is_sleepy_or_passive_device(info: Any, spec: Any = None, hints: Any = None) -> bool:
    """Return True if *info* is a sleepy/passive device that must not be wake-polled."""
    if hints is not None and bool(getattr(hints, "unreadable", False)):
        return True
    if info is None:
        return False
    did = str(getattr(info, "did", "") or "")
    model = str(getattr(info, "model", "") or "").strip()
    proto = str(getattr(info, "protocol", "") or "").strip().lower()
    mains_occ = is_mains_occupancy_model(model)
    if did.startswith("blt.") and not (mains_occ and proto in ("mesh", "ble_mesh")):
        return True
    extra = getattr(info, "extra", None)
    if isinstance(extra, Mapping) and (extra.get("sleepy") or extra.get("battery_powered") or extra.get("passive")):
        return True
    if hints is None and model:
        with contextlib.suppress(Exception):
            spec_arg = spec if (spec is not None and hasattr(spec, "services")) else None
            hints = device_hints(spec_arg, model)
        if hints is not None and bool(getattr(hints, "unreadable", False)):
            return True
    services = getattr(spec, "services", None)
    svc_names = (
        {str(getattr(svc, "name", "") or "").lower() for svc in services.values()}
        if isinstance(services, Mapping)
        else set()
    )
    if svc_names & _MAINS_ACTUATOR_SERVICES:
        return False
    if proto in _SLEEPY_PROTOCOLS:
        return True
    has_battery = "battery" in svc_names or (
        spec is not None
        and callable(getattr(spec, "iter_props", None))
        and any(
            str(getattr(getattr(p, "urn", None), "name", "") or getattr(p, "name", "") or "").lower()
            == "battery-level"
            for p in spec.iter_props()
        )
    )
    if mains_occ or ("occupancy-sensor" in svc_names and not has_battery):
        return False
    model_low = model.lower()
    urn_low = str(
        getattr(info, "urn", "") or getattr(getattr(spec, "urn", None), "raw", "") or ""
    ).strip().lower()
    if proto == "zigbee":
        # Gateway-cached Zigbee sensors report via powered gateway RAM; only locks/doorbells are wake-guarded.
        if (
            model_low.startswith("lock.")
            or any(tok in model_low for tok in _ZIGBEE_SLEEPY_MODELS)
            or any(tok in urn_low for tok in _ZIGBEE_SLEEPY_URNS)
            or bool(svc_names & _ZIGBEE_SLEEPY_SVCS)
        ):
            return True
        return False
    if model_low.startswith("lock.") or any(tok in model_low for tok in _SLEEPY_MODEL_TOKENS):
        return True
    if any(tok in urn_low for tok in _SLEEPY_URN_TOKENS):
        return True
    if svc_names & _SLEEPY_SPEC_SERVICES:
        return True
    if "battery" in svc_names and proto != "cloud" and "camera-control" not in svc_names:
        return True
    return False
TICK_S = 1.0                    # path health look for paths that cannot notify (and after wake())
CALM_TICK_S = 5.0               # ... while every path stays up and nothing is queued
CALM_AFTER = 5                  # consecutive quiet looks before the slow interval starts
RECONNECT_READ_DELAY_S = 0.5    # gather devices of a path that came back, then read (< 2 s)
READ_MIN_GAP_S = 60.0           # at most one extra read per device per minute
SILENCE_FACTOR = 3.0            # silent for 3x the usual report gap ...
SILENCE_MIN_S = 300.0           # ... but at least 5 minutes
SILENCE_NO_HISTORY_S = 3600.0   # devices that reported too rarely to have a usual gap
SILENCE_CHECK_S = 60.0
REPORT_MERGE_S = 1.0            # pushes closer than this belong to one report
GAP_SAMPLES = 16
MIN_GAP_SAMPLES = 3
READ_CONCURRENCY = 8
_MAX_TRACKED_DIDS = 4096
EVENT_KEEP = 1024               # remembered event identities
EVENT_TTL_S = 3600.0
CROSS_PATH_WINDOW_S = 1.0       # same event over a second path within this window = duplicate
SOURCE_TS_KEYS = ("timestamp", "ts", "time", "source_ts")
CENTRAL_DOWN_GRACE_S = 60.0     # central hub must be gone this long before an issue shows
ISSUE_LOGIN = "login_expired"
ISSUE_CENTRAL = "central_unreachable"
ISSUE_CERT = "cert_renewal_failed"
ISSUE_ESPHOME_CONFLICT = "esphome_ble_conflict"
# ---------------------------------------------------------------------- paths

def _default_clock() -> float:
    return time.monotonic()
class PathWatch:
    """Edge detector over ``transport.health.connected``, one record per transport instance."""

    def __init__(self, clock: Callable[[], float] = _default_clock) -> None:
        self.clock = clock
        self._up: dict[int, bool] = {}
        self._down_seen: dict[int, float] = {}       # last tick that saw the instance down
        self._down_since: dict[int, float] = {}      # first tick of the current outage
        self._kind_of: dict[int, str] = {}
        self._ever_up: set[int] = set()
        self._refs: dict[int, Any] = {}              # pin instance lifetime until forget()
        self.reconnects: dict[str, int] = collections.Counter()
        # kind -> last tick at which every instance of that kind is down
        self.kind_down_seen: dict[str, float] = {}

    def observe(self, transports: Iterable[tuple[str, Any]]) -> list[tuple[Any, bool]]:
        """Record one look at every path.

        Returns ``(transport, first)`` for each path that is up now after being down at the last
        look; ``first`` is true on the path's initial boot connect."""
        now = self.clock()
        back: list[tuple[Any, bool]] = []
        kinds_up: dict[str, bool] = {}
        for _name, t in transports:
            key = id(t)
            self._refs[key] = t
            kind = kind_str(getattr(t, "kind", "?"))
            self._kind_of[key] = kind
            up = bool(getattr(getattr(t, "health", None), "connected", False))
            kinds_up[kind] = kinds_up.get(kind, False) or up
            prev = self._up.get(key)
            self._up[key] = up
            if not up:
                self._down_seen[key] = now
                self._down_since.setdefault(key, now)
                continue
            self._down_since.pop(key, None)
            first = key not in self._ever_up
            self._ever_up.add(key)
            if prev is False:
                if not first:
                    self.reconnects[kind] += 1
                back.append((t, first))
        for kind, up in kinds_up.items():
            if not up:
                self.kind_down_seen[kind] = now
        return back

    def note(self, t: Any) -> None:
        """A path reported a change of ``health.connected`` (push, between looks).

        A drop is recorded at once, so short outages between looks still count and the next
        :meth:`observe` reports the path as back. When the last instance of a kind comes back,
        the replay bound advances to that moment."""
        key = id(t)
        self._refs[key] = t
        now = self.clock()
        kind = kind_str(getattr(t, "kind", "?"))
        self._kind_of[key] = kind
        up = bool(getattr(getattr(t, "health", None), "connected", False))
        if up:
            if self._up.get(key) is False:
                self._down_seen[key] = now
                if self._kind_all_down(kind):
                    self.kind_down_seen[kind] = now
            return
        # The outage clock (``down_for``) starts on the look scheduled for the next loop turn.
        self._up[key] = False
        self._down_seen[key] = now
        if self._kind_all_down(kind):
            self.kind_down_seen[kind] = now

    def _kind_all_down(self, kind: str) -> bool:
        return not any(self._up.get(k) for k, kd in self._kind_of.items() if kd == kind)

    def forget(self, t: Any) -> None:
        """Drop the records of a path that left the router (rescan, rebuild)."""
        key = id(t)
        self._up.pop(key, None)
        self._down_seen.pop(key, None)
        self._down_since.pop(key, None)
        self._kind_of.pop(key, None)
        self._refs.pop(key, None)
        self._ever_up.discard(key)

    def down_since(self, t: Any) -> float | None:
        """Clock value the current outage of ``t`` started at, or ``None`` when it is up."""
        return self._down_since.get(id(t))

    def all_up(self) -> bool:
        """True when the last look found every path up (also with no path at all)."""
        return all(self._up.values())

    def down_for(self, t: Any) -> float:
        """Seconds the instance has been seen down without a break (0 when up)."""
        since = self._down_since.get(id(t))
        return 0.0 if since is None else max(0.0, self.clock() - since)

    def replay_bound(self, kind: str) -> float | None:
        """Events of ``kind`` stamped before this moment predate its last reconnect."""
        return self.kind_down_seen.get(kind)
