"""UniHome benchmarks. Loopback fakes only; never touches a real host or device.

Run:  .venv/bin/python -m bench            (all, ~1 min)
      .venv/bin/python -m bench --quick    (tiny sample counts, for smoke tests)
      .venv/bin/python -m bench transports router proposals fanout startup
"""
