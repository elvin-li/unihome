"""P1-13: the same-host bench's xh model is derived from xh's timer constants."""
from bench.ha_load import XH_TIMERS, xh_idle_wakeups


def test_xh_model_from_timer_constants():
    assert XH_TIMERS == {"mips_loop_s": 1.0, "lan_keepalive_min_s": 10.0, "lan_keepalive_max_s": 50.0}
    assert xh_idle_wakeups(50) == {"steady": 2.5, "after_start": 4.5}
    assert xh_idle_wakeups(500) == {"steady": 7.0, "after_start": 27.0}
