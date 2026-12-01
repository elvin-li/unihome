# UniHome performance (round R1, lane `perf`)

All numbers come from `bench/`, against loopback fakes only (`loopback_only()` makes any
connect or `sendto` to a non-loopback address raise). No device, no LAN, no production hub.
Raw results: `bench/results/r1.json`.

```
.venv/bin/python -m bench --profile --best-of 3 --json bench/results/r1.json   # full, ~3 min
.venv/bin/python -m bench --quick                                              # smoke, ~10 s
.venv/bin/python -m bench router proposals                                     # one group
.venv/bin/python -m pytest -q tests/perf                                       # harness tests
```

Groups: `transports` (round trip per transport), `router` (overhead vs direct call),
`proposals` (what-if numbers for the router fixes below), `fanout` (bus to MQTT at
5000 props/s and more), `startup` (imports, daemon start, idle CPU and RSS).

## How to read the numbers

* A loopback fake answers in microseconds, so each figure is the cost of UniHome's own code
  (framing, crypto, parsing, bookkeeping, event loop hops) plus loopback I/O. Real latency
  is that plus radio and device time, which UniHome cannot change. Compare transports with
  each other and with the 30 ms budget, not with a wall clock on a real device.
* Machine: Apple M-series, 10 cores, Python 3.12.16, macOS. Other lanes were running tests at
  the same time (load average 5 to 18 during the runs). Neighbours can only make a sample
  slower, so `--best-of 3` keeps the least disturbed run per metric. Re-run on a quiet box
  before quoting p99 outside this repo. Fan-out and startup run once.
* Times are ms unless the name says `us`. p99 on 300 samples is the 3rd-worst sample.

## Targets from `docs/ARCHITECTURE.md`

| Target | Measured | Verdict |
| --- | --- | --- |
| Local command round trip p50 < 30 ms (xiaomihub, gateway_root, central_mips) | 0.11 to 0.20 ms of UniHome code, through the router 0.3 to 0.4 ms (6.1 ms with the default write window, see H1) | met, with 99% of the budget left for the device |
| miio: one UDP round trip per batched `get_properties` (up to 16 props) | 16 props in 1 packet: 0.24 ms, 40 props: 3 packets, 0.60 ms | met; 3 packets are sent one after another (H5) |
| Push first, polling only without push | push to bus 0.04 to 0.09 ms p50 on all push transports | met |
| Idle daemon RSS < 60 MB | 41 MB (2 devices) to 45 MB (1500 entities) | met |
| Zero busy loops | idle daemon 0.3 loop wakeups/s, 0.11 ms CPU in 6 s; every transport 0 to 2 wakeups/s | met |

## 1. Round trip per transport (loopback fakes, p50 / p99 ms)

| Transport | Operation | p50 | p99 |
| --- | --- | --- | --- |
| xiaomihub (MQTT) | set, waits for the hub echo | 0.169 | 0.366 |
| | get, from cache | 0.0015 | 0.0018 |
| | action (publish only) | 0.012 | 0.048 |
| | push to bus | 0.058 | 0.130 |
| gateway_root (MQTT) | get, cold, one request to the gateway | 0.178 | 0.369 |
| | get, from cache | 0.001 | 0.001 |
| | set, waits for echo | 0.107 | 0.230 |
| | action (publish only) | 0.009 | 0.014 |
| | push to bus | 0.041 | 0.110 |
| central_mips (TLS MQTT) | get 1 prop | 0.202 | 0.398 |
| | get 2 props | 0.269 | 0.520 |
| | set | 0.148 | 0.339 |
| | action | 0.145 | 0.312 |
| | push to bus | 0.054 | 0.129 |
| miio_lan (UDP, encrypted) | get 1 prop | 0.212 | 0.407 |
| | get 16 props (1 packet) | 0.238 | 0.448 |
| | get 40 props (3 packets) | 0.597 | 0.987 |
| | set | 0.175 | 0.353 |
| | action | 0.107 | 0.252 |
| | first request incl. handshake | 0.70 (single) | |
| cloud_http | get 1 / get 2 | 0.186 / 0.179 | 0.410 / 0.368 |
| | set / action | 0.180 / 0.169 | 0.353 / 0.356 |
| cloud_mqtt | push to bus | 0.086 | 0.474 |

Start time (call to ready, with a fake peer): xiaomihub 1.4 ms, gateway_root 0.6, central_mips
4.2 (TLS handshake), miio_lan 0.1, cloud_mqtt 3.2. Idle CPU of each transport: at most 0.18 ms
per second, at most 2 loop wakeups per second.

Reading: all six transports spend 0.1 to 0.3 ms of their own code per request, within a factor
of 2 of each other. Nothing in a transport is a latency problem. The ordering by real-world
speed will come from the network, not from this code, so the router's measured-latency
reordering (2x rule) is what separates paths in practice.

## 2. Router overhead (fake transports that answer inline)

| Call | Direct p50 | Through router p50 | Overhead p50 / p99 |
| --- | --- | --- | --- |
| get 1 prop, 1 reachable path | 0.001 | 0.198 | 0.197 / 0.385 |
| get 1 prop, 3 reachable paths | 0.001 | 0.205 | 0.204 / 0.546 |
| get 16 props | 0.009 | 0.278 | 0.268 / 0.557 |
| action | 0.0004 | 0.085 | 0.085 / 0.182 |
| set 1 prop, default `coalesce_window` 5 ms | 0.001 | **5.92** | **5.92** / 6.67 |
| set 1 prop, `coalesce_window=0` | 0.001 | 0.150 | 0.149 / 0.355 |
| get, 8 devices in one call | 0.009 (sequential) | 0.656 | |

Candidate ordering (`candidates()`, runs on every request, full 512-sample windows):
18 us with 1 path, 119 us with 3 paths, 512 us with 6 paths.

Throughput, 100 reads in flight over 64 devices: 10.9k ops/s routed against 101k ops/s direct.
Failover with the first path's circuit open costs the same as a healthy read (0.20 ms).

## 3. Hub fan-out (bus to core `Hub` cache to MQTT bridge to broker)

Setup: 200 devices x 5 numeric sensors = 1000 entities, real `Hub`, real `MqttBridge` and
`MqttClient`, a sink broker in a separate process. The producer runs inside the daemon's loop
and stamps each value with its send time, so latency is bus publish to broker receive. CPU
figures include the producer and the core Hub store (about 9 us per prop).

| Offered props/s | Delivered | CPU, % of one core | CPU per prop | End-to-end p50 / p99 | Loop lag p99 | Max pending tasks |
| --- | --- | --- | --- | --- | --- | --- |
| 5000, bus + core Hub only (no MQTT) | all | 4.4 | 8.8 us | n/a | 0.96 ms | 0 |
| 1000 | all | 8.5 | 85 us | 0.27 / 1.15 ms | 0.90 ms | 15 |
| **5000** | **100%** | **17.7** | **35 us** | **0.54 / 7.7 ms** | 3.2 ms | 73 |
| 10000 | all | 23.3 | 23 us | 0.67 / 2.0 ms | 1.7 ms | 64 |
| 20000 | all | 39.8 | 20 us | 1.2 / 11.4 ms | 3.5 ms | 795 |
| 40000 | all | 72.4 | 18 us | 2.3 / 16.8 ms | 12.8 ms | 1474 |

* 5000 props/s uses under a fifth of one core and loses nothing. The ceiling is about 50k/s
  (one core saturated), 10x the target. RSS does not grow during a run (0.0 to 0.1 MB).
* Per-prop cost at 1000/s is higher because each wakeup of the loop is not amortised; this
  is expected and costs little in absolute terms (8.5% of a core).
* A burst of 5000 events published in one synchronous loop (a gateway reconnect state dump)
  blocks the event loop for 38 ms, and the last message reaches the broker 110 ms later
  (end-to-end p50 59 ms, p99 69 ms; loop lag p99 65 ms).

## 4. Startup, memory, idle

| Measurement | Value |
| --- | --- |
| Bare `python -c pass` | 24 ms |
| Import cost, cumulative RSS | aiohttp 76 ms, 14 MB; cryptography 20 ms, 5 MB; `unihome.core.hub` 11 ms; all 6 transports + ble ~48 ms, 2 MB; `unihome.daemon.app` 25 ms, 2.5 MB. Total 24 MB to 48 MB, ~190 ms |
| Daemon `start()` call (demo stack, MQTT connect) | 2 ms |
| Ready incl. HA discovery of 4 / 250 / 1500 entities | 53 / 53 / 122 ms |
| RSS after start, idle | 41.1 / 41.6 / 45.2 MB (4 / 250 / 1500 entities) |
| Idle over 6 s | 0.11 ms CPU, 0.3 loop wakeups/s |
| Per-entity memory | about 3 KB (1500 entities add 4.1 MB over the 4-entity case) |

Cold start of `python -m unihome` to a serving daemon is dominated by imports (about 120 to
160 ms in the child, aiohttp is half). `unihome/daemon/http_api.py` imports aiohttp on the
default path, so deferring it would save RSS only for installs with HTTP disabled.

## 5. Hotspots and proposed fixes

Ordered by effect on a user-visible number. Owner is the lane that must make the change; this
lane edited none of them. `bench/proposals.py` prototypes H2 and H3 by patching the router in
memory so the gain is measured, not guessed.

### H1. Router `set_props` waits 5 ms before sending (router lane)

`RouterConfig.coalesce_window = 0.005` starts a timer for every first write to a device, so
every `set_props` costs 5.9 ms p50 (6.7 ms p99) even when nothing else is queued. Against the
30 ms command budget that is 20% spent waiting. With `coalesce_window=0` the same call is
0.15 ms.

Proposal: leading-edge send. Send the first write immediately; while it is in flight, batch
whatever arrives and send that as the next write (the per-device serialisation already exists in
`_flush`). Rapid sequences (a slider drag) still coalesce, a single tap pays nothing. No
configuration change is needed for the common case, so it also needs no tuning by the user.

### H2. `PathStats` sorts its whole latency window on every read (router lane)

`percentile()` copies and sorts up to 512 samples. `candidates()` calls `_latency()` for each
path, and again inside the pairwise comparison, so one request sorts about `n^2` times. cProfile:
`sorted` is 32 us per request, 9% of the request's CPU, and `candidates()` is 119 us with 3 paths
and 512 us with 6.

Measured fix (cache the sorted list, invalidate on `add_latency`): `candidates()` 119 us to
7 us with 3 paths, 491 us to 20 us with 6. Cost is one `sorted()` per new sample instead of per
read. Better still, keep the p50/p95 in the path stats and refresh them every N samples, since
the ordering only needs a rough value.

### H3. A routed read takes about 9 event loop iterations (router lane)

cProfile of 5000 sequential `get_props`: 45000 `kqueue` polls, 9 per request, about 140 us per
request in selector syscalls alone, out of 380 us total under the profiler. Causes: `_get_did`
creates a task for read de-dup, `_route` creates a task per attempt and waits with
`asyncio.wait`, and `_attempt` wraps the call in `wait_for`.

Measured fix (`proposals.py`, fast route: when hedging is off, await the first healthy
candidate inline and only fall into the task loop if it fails):

| | Baseline | Fast route | Fast route + H2 |
| --- | --- | --- | --- |
| get 1 prop, p50 | 0.202 ms | 0.148 ms | 0.148 ms |
| get 1 prop, p99 | 0.415 ms | 0.289 ms | 0.378 ms |
| 100 in flight, ops/s | 11.1k | 14.3k | 15.4k |

The gain is about 50 us per call, small in absolute terms. Do H1 and H2 first. H3 matters when
a client such as an HA dashboard reads dozens of devices at once.

### H4. MQTT bridge: one task, one `send()` and one `drain()` per prop (daemon lane)

At 5000 props/s, `socket.send` is 11 us of about 35 us per prop (31% of the daemon's CPU),
14980 syscalls for 14980 props. `_on_prop` spawns a task per PROP event, so 40000 props/s
leaves 1474 tasks pending, and a 5000 event burst blocks the loop 38 ms in the synchronous bus
handlers and delivers the last message 110 ms later.

Proposal: keep a dict `topic -> latest payload` and one flusher task that writes all pending
publishes with a single `write()` and one `drain()` per loop turn. Last-value-wins is correct for
retained state topics and bounds memory under a burst. Also bound the work done synchronously
in `_on_prop` so a state dump does not stall command handling. Expected: one `send` per batch
instead of per prop, so about 30% less CPU at 5000/s and a short, bounded burst. Not
prototyped here; it needs a change inside `MqttBridge` and `MqttClient`.

### H5. miio batches are sent one after another (miio lane)

`_get_dev` loops over 16-prop chunks and awaits each (`transport.py:350`). A device with 40
props takes 3 round trips: 0.60 ms against 0.24 ms for 16 props on loopback, which scales
linearly (0.2 ms per packet). On a real LAN, with 5 to 30 ms per round trip, a full-device
refresh of 40 props is 15 to 90 ms instead of one RTT. Many Xiaomi devices tolerate two requests
in flight; some drop packets under more. Proposal: send chunks with `gather` and a per-device
concurrency of 2 (config option), falling back to sequential when a request times out. Cannot be
validated against a fake; needs a test on one real device owned by the user.

### H6. cloud MQTT client leaves un-awaited failed tasks at shutdown (cloud lane)

`MqttClient._run` (`unihome/transports/cloud/mqtt_client.py:394`) creates `reader_task` and
`ping_task`, then waits for the first to finish. If `stop()` cancels `_run` during that wait, the
two tasks are neither cancelled nor awaited. The bench shows asyncio logging `Task exception was
never retrieved` for `_reader_loop` (`IncompleteReadError`) and `_ping_loop` (`MqttError: not
connected`) after every `CloudMqttTransport.stop()`. Harmless to correctness, but it is log noise
in a daemon and hides real unretrieved exceptions.

Proposal: wrap the wait in `try/finally`, cancel both tasks and `await asyncio.gather(...,
return_exceptions=True)`.

### Not a problem (checked)

* Transports: no per-request cost above 0.3 ms p50; push latency 0.04 to 0.09 ms.
* Memory: flat during 160k props (RSS delta 0.0 to 0.1 MB). `Hub._state` is bounded by the
  number of keys.
* Idle: 0 to 2 wakeups/s on every transport, 0.3 on the daemon. No busy loop anywhere.
* The 40k props/s result shows p99 of 17 ms, so a spike from a noisy gateway cannot starve
  command handling at the expected scale.

## 6. Limits of this data

* Fakes are zero-latency and in-process; the sink broker is a separate process but on the same
  loopback and the same machine. Real MQTT brokers add a hop (about 0.1 to 0.5 ms).
* TLS cost is real for `central_mips` (ECDSA P-256 on loopback) but the cloud paths run without
  TLS, so cloud numbers exclude handshake and certificate work.
* The 3000-sample proposals run and the fan-out run were taken at load average 5 to 9; p99 can
  move by a factor of 2 to 3 on a noisier machine, p50 by 10 to 30%.
* xiaomihub `set_props` waits for the hub echo (`confirm_timeout_s`); the fake echoes at once.

## 7. R5: routing per device and per operation (lane `route`)

What changed in `unihome/router/`:

* Latency, failures and counters are kept per (path, device, op) with op in read, write,
  action, plus `event` observed on the bus. Ordering uses the op's own window first.
* A path with 30% or more failed attempts among its last 5+ for (device, op) in 60 s is
  demoted behind the working paths, and returns once the failures age out.
* Reads prefer a path that pushed state for the device in the last 10 min (its cache is
  current; no device traffic). `push_sources(did)` tells a poller it can back off.
* Every 16th read of a device goes first to a local path that is unmeasured or whose read
  sample is older than 5 min, so a faster path is found without operator input.
* A timed-out action never fails over, whether the router, a `TimeoutError` in the cause
  chain or the transport's own "timeout" error reported it. `failover_actions_on_timeout`
  was removed.
* `explain(did)` gives the order per op with reason codes, timeouts, hedge delays, push
  sources and a local/cloud badge with an en/zh tooltip line (also in `snapshot()`).

### Per-path tuning

| Path (kind) | Read timeout when another path is left | Hedge reads into it | Writes / actions |
| --- | --- | --- | --- |
| xiaomihub (link or MQTT, one learned window) | max(0.75 s, 4 x p99) | yes | cap 10 s |
| gateway_root | max(0.75 s, 4 x p99) | yes | cap 10 s |
| central_mips | max(1.0 s, 4 x p99) | yes | cap 10 s |
| miio_lan (incl. LAN push), Aqara LAN (`miio_lan#n`) | max(1.0 s, 4 x p99); per-instance floor via `timeout_floor_by_name` | yes | cap 10 s |
| ble (adapter, push only) | n/a (not a router path) | n/a | n/a |
| cloud_mqtt (push only) | n/a (`can_reach` is false) | n/a | n/a |
| cloud_http, Aqara cloud | max(2.0 s, 4 x p99) | no (`hedge_to_cloud=False`) | cap 10 s |

The adaptive timeout needs 20 read samples and never applies to the last path, so a device
with one path keeps the transport's own retries. Writes keep the cap because a write that
is cut short can still land after the next write and leave the device in the older state.
Hedge delay is the first path's read p95 for the device, clamped to 5 ms to 1 s; 50 ms
before it is measured. With 5% of reads past p95, hedging adds about 5% extra reads.

### Before / after (`python -m bench routing router --best-of 3`)

Both runs on the same box minutes apart, before = commit 1c957e1 extracted to scratch.
The box was heavily loaded (load average 70 to 130), so absolute router overhead numbers
are inflated 3 to 5x against section 2; compare the routing rows, which are dominated by
the fakes' sleeps. Raw: `bench/results/r5-before.json`, `bench/results/r5-after.json`.

| Scenario (fake latencies) | Metric | Before | After |
| --- | --- | --- | --- |
| split_ops: hub read 30 ms / write 2 ms, miio read 3 ms / write 25 ms | read mean / p50 | 34.0 / 32.6 ms | **11.1 / 6.7 ms** |
| | write mean / p50 | 4.1 / 3.2 ms | 4.3 / 3.5 ms (hub kept for writes) |
| | reads on miio | 0 of 300 | 255 of 300 |
| flaky: hub fails 40% fast, miio 8 ms | read mean | 12.7 ms | 13.6 ms |
| | attempts sent to the failing hub | 22 | **6** |
| read_tail: gateway 2 ms, 5% stall 500 ms; miio 10 ms | read p99 / mean | 503 / 30.4 ms | **22.8 / 5.3 ms** (19 hedges) |
| write_tail: gateway 2 ms, 5% stall 1.5 s; miio 10 ms | write p99 | 1505 ms | 1505 ms (unchanged by design, see above) |

Router CPU per read (`time.process_time`, 3 inline fakes, best of 5 x 3000, same load):

| Config | Before | After |
| --- | --- | --- |
| default | 265 us | 399 us (hedged reads now on: one task + timed wait per read) |
| `hedge_reads=False` | 237 us | 268 us |
| `hedge_reads=False, explore_every=0` | | 324 us (noise; same code path as above) |

Reading: the per-op windows and the extra bookkeeping cost about 30 us of CPU per read; the
hedged-read task costs about 130 us more when a device has two or more local paths. Against
device round trips of 5 to 30 ms that is under 3%, and it buys the p99 drop from 503 ms to
23 ms on a stalling path. Turn `hedge_reads` off for a large polled fleet on a weak CPU.
`candidates()` with 1 path dropped from 1.4 to 0.6 us (single-path fast order). Re-run on a
quiet box before quoting the overhead numbers.

### R5 follow-up: tail-gated hedging, final before / after

Hedged reads now arm only on a path with a measured slow tail: after 20 read samples, a
path whose read p99 is at most 4 x its p50, or at most its hedge delay, is read inline
with no hedge timer (`hedge_tail_ratio`, 0 = always hedge). A stall on such a path is
still cut by the adaptive read timeout. This removes the hedge task cost from the common
case (a steady local path) and keeps the read_tail win.

Same box, same minutes, before = commit 1c957e1 (R4 router), after = this branch. Load
average 70 to 106 during the runs. Raw: `bench/results/r5-final-before.json`,
`bench/results/r5-final-after.json`.

| Scenario (fake latencies) | Metric | Before | After |
| --- | --- | --- | --- |
| split_ops: hub read 30 / write 2 ms, miio read 3 / write 25 ms | read mean / p50 | 32.9 / 32.2 ms | **10.7 / 5.9 ms** |
| | write mean / p50 | 3.6 / 3.0 ms | 4.5 / 3.7 ms (hub kept for writes) |
| flaky: hub fails 40%, miio 8 ms | attempts sent to the failing hub | 22 | **5** |
| read_tail: gateway 2 ms, 5% stall 500 ms; miio 10 ms | read p99 / mean | 502.6 / 30.3 ms | **30.9 / 7.9 ms** (16 hedges) |
| write_tail: gateway 2 ms, 5% stall 1.5 s | write p99 | 1503 ms | 1506 ms (writes keep the cap by design) |

Router CPU per call (`time.process_time`, inline fakes, best of 3 runs x 5 x 3000):

| Call | Before | After |
| --- | --- | --- |
| read, 3 paths, default config | 92.6 us | 106.7 us |
| read, 3 paths, `hedge_reads=False` | 97.1 us | 114.0 us |
| read, 1 path | 50.9 us | 63.7 us |
| write, 3 paths | 65.8 us | 65.0 us |
| action, 3 paths | 37.4 us | 39.6 us |
| `candidates()`, 1 / 3 / 6 paths (wall) | 1.4 / 6.1 / 20.9 us | 0.6 / 9.6 / 17.2 us |

Per-op learning costs about 14 us per read (two more latency windows and an outcome
record). The first R5 cut cost 130 us more than that per read with hedging on; tail-gating
brings the default config back to within 15% of R4. Throughput with 100 reads in flight
over 64 devices: 6.6k ops/s before, 8.9k after (noisy at this load).

### Router test coverage

`tests/router` has 224 tests: a decision matrix (`test_r5_matrix.py`: every op x failure
type x inline / hedged loop, flapping paths, pins, hedging on and off, timeouts per path
kind), a hypothesis property (`test_r5_property.py`: `candidates()` is a permutation of
the reachable paths for every op, open circuits last, pin first, same as `explain()`),
and edge cases (`test_r5_edges.py`). Branch coverage of `unihome/router`: 99%.

```
.venv/bin/python -m pytest -q tests/router --cov=unihome.router --cov-branch --cov-report=term-missing
```

## 8. Same-host load in one HA install vs ha_xiaomi_home (backlog P1-13)

Run: `.venv/bin/python -m bench.ha_load --sizes 50,500 --seconds 20 --json bench/results/r5-ha-load.json`
(2026-12-01, macOS arm64, Python 3.12, other lanes' test runs on the same machine).
Each size is its own process: the UniHome integration under the `tests/ha` offline harness
(HA stubs, the real UniHome stack, fake transports, no sockets), half lights and half plugs on
one fake xiaomihub path, 60 s safety poll on. Windows are 20 s.

| Devices (entities) | RSS MB | CPU s per min, idle | CPU s per min, 1 push/device/min | Loop wakeups/s, idle | Loop wakeups/s, pushes | xh idle timer wakeups/s (model) |
| --- | --- | --- | --- | --- | --- | --- |
| 50 (250) | 59.5 | 0.007 | 0.068 | 1.0 | 11.7 | 2.5 steady, 4.5 after start |
| 500 (2500) | 69.5 | 0.026 | 0.134 | 1.1 | 19.0 | 7.0 steady, 27 after start |

How to read it:

* UniHome's idle wakeups do not grow with the device count: no per-device timer exists; the
  only periodic work is the safety poll and the supervisor tick.
* ha_xiaomi_home was **not run**. It needs a real HA core and a cloud login, and the lane rules
  forbid running it against devices. Its column is a lower bound computed from its timer
  constants in v0.5.0: a 1 s MQTT loop timer per MIPS client (cloud MQTT and one central hub
  assumed, so 2/s), plus one keepalive per LAN device that starts at 10 s and backs off to 50 s
  (half the devices assumed on LAN). It counts timers only; message handling, its separate
  internal event loop thread and HA state writes come on top. RSS and CPU for xh are left
  empty on purpose rather than guessed.
* Push wakeups include HA-side fan-out (one entity state write per changed property) and the
  bench's own pacing is subtracted; the stub HA has no recorder or frontend, so a real HA adds
  its own cost per state write for both integrations alike.
* `setup_s` in the JSON (2.5 s and 17 s) is dominated by the stub's `async_block_till_done`
  waits, not by UniHome; use `bench startup` for start-up timing.

## R5 lane `dedup`: one MQTT client, shared wire helpers (before / after)

What changed: the five MQTT 3.1.1 clients (cloud, central hub, daemon, rooted gateway,
xiaomihub) now run on one implementation, `unihome/net/mqtt.py` (codec, one-link
`MqttSession`, reconnecting `MqttClient`). The per-transport modules keep their names and
call signatures as thin adapters: 1857 lines became 724 plus 873 shared. Reconnect and
retry delays come from `unihome/net/backoff.py`, and wire JSON from `unihome/net/jsonwire.py`.

How it was measured: `python -m bench --best-of 3 transports fanout`. The `before` run used
a detached checkout of `a84d586` (the lane base) and the `after` run used this branch, run
one after the other on the same machine, twice each. The table shows the smaller of the two
runs. Files: `bench/results/r5-dedup-before.json`, `bench/results/r5-dedup-after.json`.

**Caveat: the machine was under heavy load from other jobs** (load average 117 to 176 on
10 cores during every run, against 5 to 9 in R1). p50 values moved by 20 to 40% between
two runs of the same code, so only the `min` column, and differences much larger than
that, mean anything.

| transport | operation | min before | min after | p50 before | p50 after |
| --- | --- | ---: | ---: | ---: | ---: |
| xiaomihub | set_confirmed | 0.153 | 0.167 | 0.398 | 0.361 |
| xiaomihub | action_publish | 0.010 | 0.011 | 0.014 | 0.016 |
| xiaomihub | push_to_bus | 0.051 | 0.053 | 0.093 | 0.125 |
| gateway_root | get_cold | 0.156 | 0.164 | 0.329 | 0.378 |
| gateway_root | set_echoed | 0.142 | 0.162 | 0.373 | 0.350 |
| gateway_root | push_to_bus | 0.046 | 0.042 | 0.120 | 0.101 |
| central_mips | get_1 | 0.371 | 0.421 | 0.958 | 1.034 |
| central_mips | set_1 | 0.347 | 0.385 | 0.872 | 0.861 |
| central_mips | action | 0.314 | 0.314 | 0.604 | 0.605 |
| central_mips | push_to_bus | 0.085 | 0.078 | 0.154 | 0.146 |
| miio_lan | get_16_one_packet | 0.255 | 0.286 | 0.578 | 0.515 |
| miio_lan | get_40_three_packets | 0.648 | 0.646 | 1.540 | 1.127 |
| cloud_mqtt | push_to_bus | 0.077 | 0.073 | 0.163 | 0.113 |

All times are ms on loopback fakes. Fan-out (bus to hub to daemon bridge to broker): daemon
CPU per prop was 9.3 to 11.4 µs before and 8.6 to 11.4 µs after at 10 000 props/s, and
0 props were lost up to 5 000/s in all runs. At 10 000/s and above the "lost or unfinished"
count changed from run to run in both versions (0 to 8 240 before, 0 to 21 832 after at
20 000/s), which follows the machine load rather than the code. Peak RSS of the bench process
was 62 to 64 MB before and 62 to 67 MB after.

Regression found and fixed in this lane: the first version of the shared receive loop cost
about 8 µs per inbound PUBLISH against 2 µs in the old xiaomihub client (20 000 QoS 0
messages over loopback, 5 runs, minimum). It read the header and the length in separate
awaits and handled each PUBLISH in its own coroutine. Reading header and first length byte
in one `readexactly(2)` and handling PUBLISH inline brought it to 2.1 to 2.3 µs against 1.9
to 2.0 µs before.

Behaviour notes (no test changed its expectation):

* Inbound QoS 1/2 is now acknowledged the same way on every link. Before, the xiaomihub
  client dropped QoS 2 without PUBREC, the daemon answered QoS 2 with PUBACK, and the rooted
  gateway client never acknowledged. None of them subscribes above QoS 0, so brokers do not
  send these.
* A truncated PUBLISH is dropped and the link stays up on every client; the central hub
  client used to close the link.
* The rooted-gateway client now waits for SUBACK, has a 10 s connect timeout, and sends a
  password only together with a username (MQTT 3.1.1 rule).
* Unit spellings: W, kW, Wh and kWh now match in any letter case, so "Watt" or "Kwh" map
  too. "MWh" (mega) is still passed through unchanged.

## R6 lane `t-e2e`: end to end through HA, with failure injection

Fake home `tests/te2e/home.py`: one path of every kind (xiaomihub, two rooted gateways,
central hub, miio LAN with push, the Aqara platform's LAN path, cloud HTTP, cloud MQTT, BLE
through the real adapter) behind the real `build_stack` -> `TransportRouter` -> `Hub` -> HA
runtime and entities -> panel websocket. Only the transports are fakes; each one waits a
fixed "device time" per call and can be made to refuse, hang, slow down, flap or fail to
start. Numbers below are the median of 3 runs of
`UNIHOME_E2E_TIMINGS=<file> .venv/bin/python -m pytest -q tests/te2e` (load average 15 to 50,
other lanes running). A normal test run records nothing.

### Latency per path (pinned through the panel, 8 writes and 8 reads each, ms)

The budget asserted by the tests is device time + 25 ms (median) or + 50 ms (single sample).
UniHome adds 0.6 to 2 ms on top of the device time on every path, end to end through HA.

| path | device | device time | write p50 via HA | read p50 via HA | router write p50 | budget |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| xiaomihub | 1001 | 2 | 2.82 | 2.89 | 2.59 | 27 |
| gateway_root | 1001 | 4 | 5.33 | 5.54 | 5.04 | 29 |
| gateway_root | 1002 | 4 | 5.39 | 5.41 | 5.13 | 29 |
| gateway_root#2 | 1002 | 4 | 5.61 | 5.93 | 5.21 | 29 |
| central_mips | 1001 | 6 | 7.83 | 7.62 | 7.62 | 31 |
| miio_lan | 1001 | 10 | 11.76 | 12.11 | 11.55 | 35 |
| miio_lan | 1004 | 10 | 11.64 | 11.78 | 11.27 | 35 |
| miio_lan#2 (Aqara LAN) | 1003 | 10 | 11.72 | 11.93 | 11.35 | 35 |
| cloud_http | 1001 to 1005 | 60 | 61.5 to 62.2 | 61.6 to 62.4 | 61.0 to 61.8 | 85 |

Unpinned, the router picks the expected path for every device: 1001 xiaomihub, 1002 the
first rooted gateway, 1003 the Aqara LAN path, 1004 miio LAN, 1005 (cloud + BLE push) cloud.

### Failure scenarios (router `attempt_timeout` 0.3 s in these tests)

| scenario | result |
| --- | --- |
| cold boot, every path offline | setup succeeds, commands fail cleanly; when paths come up, devices, entities and stored pins appear and the first write meets the single-sample budget |
| cloud down | local devices unchanged; the cloud-only device's circuit opens after 3 failures, then fails in 0.11 to 0.15 ms with no request; half-open probe recovers it |
| hub hangs mid write | write fails over to the rooted gateway in 307 ms (timeout + 5 ms); the next 2 writes pay the timeout again (306 ms), the 4th finds the circuit open: 4.6 to 5.4 ms |
| hub hangs mid action | action fails after the timeout and is not sent to another path (it may have run); a refused action does fail over |
| hub drops (availability false) | circuit forced open at once, next write 4.6 to 5.6 ms on the rooted gateway; back to the hub when it returns |
| hub flaps (every other request fails) | 20 of 20 commands land; the hub gets 4 of them before demotion, and is first again once failures age out |
| availability flaps x10 | settles on the last state, no circuit left open |
| slow hub (45 ms vs 4 ms) | reads move to the rooted gateway ("faster"), read p50 5.4 to 6.2 ms |
| hub stalls 250 ms on a read | hedged into the rooted gateway, answer in 11 to 12 ms |
| same event from 2 paths, exact resend, replay after reconnect | HA sees it once; replay dropped; a new event passes |
| old prop value resent | state not rolled back |
| BLE beacon / miio LAN push | those devices are skipped by the HA poll loop |
| cert renewal on the central hub | pinned device's commands go to a fallback during the reconnect, back on the hub after |
| cloud token expiry | one reauth flow and one repair issue; every local path keeps its latency |
| reload with pins and filters | 26 to 31 ms; pins (incl. `gateway_root#2`) and room filters survive |

### 500 devices (6 local paths + cloud, 2500 entities)

| metric | value |
| --- | --- |
| boot through HA (setup, entities, initial reads) | 2.3 to 2.7 s |
| whole-house write sweep (500 concurrent `async_set`) | 62 to 66 ms; every write on its local path, none on the cloud |
| read p50 afterwards (sequential sample of 20) | 5.4 to 6.0 ms |
| per-path p50 / p95 during boot + sweep (all ops) | 8 to 27 / 42 to 49 ms |

### Bugs found and fixed (each with a regression test)

* HA runtime pinned a device by path *kind*: pinning `gateway_root#2` pinned the first rooted
  gateway. It now pins by path name (`test_every_path_meets_its_latency_budget`).
* A stored pin whose path could not reach the device at setup (cold boot) was dropped for
  good. It now waits and is applied when the device appears or comes online
  (`test_cold_boot_with_everything_offline_then_paths_come_up`).
* The BLE adapter published radio frames with `source=None`, so the router never counted BLE
  as push and pollers kept polling BLE-fed devices. They carry `TransportKind.BLE` now
  (`test_ble_beacons_count_as_push_for_the_router`).

### R5 carry-overs done here

* The router keeps latency and failure windows per channel (`stats_name` = `xiaomihub@link-unix`,
  `xiaomihub@mqtt`, ...). Pins, priorities and circuits stay per path. `metrics()` shows the
  current channel's numbers plus `channels`; `explain`/`snapshot` rows carry `channel`.
* `AdaptivePoller(push_sources=router.push_sources)` and the HA poll loop skip devices with
  fresh push (the poller ignores its own kind, so its own publications never stop it).

### Open questions

* HA passes neither `router` tuning nor `platforms` (Aqara) to `build_stack`; the fake home
  adds them through the stack-factory hook. With the default `attempt_timeout` (10 s), a hub
  that hangs mid write costs 10 s per command for the first 3 commands before the circuit
  opens (writes are never cut by the adaptive read timeout, by design).

## R8 lane `perf3`: name-match answers cached per (element, glob set)

While entities are built, `customizes.names._hit(names, patterns)` runs for every spec element
and every customization option. The element name sets are already shared frozensets
(`_element_names`), so the answer for one (name set, glob tuple) pair is now cached
(`_hit_cached`, LRU of 16384 entries, the same bound as `_element_names`, about 2.5 MB when
full). Plain sets and lists skip the cache. Answers are checked against the one-regex-per-glob
reference with hypothesis (`tests/perf3/test_hit_cache.py`).

`python -m bench.scale --sizes 500,2000 --idle 0.2`, median of alternating runs (3 before,
5 after), load 0.7-1.5 per core:

| Devices | ready before | ready after | setup CPU before | setup CPU after | RSS after setup |
| --- | --- | --- | --- | --- | --- |
| 500 | 600 ms | 485 ms | 595 ms | 482 ms | 77.3 -> 77.4 MB |
| 2000 | 2588 ms | 2283 ms | 2524 ms | 2165 ms | 136.5 -> 135.8 MB |

The bench has two models (lights and plugs), so it never fills the cache; a home with many
models gets fewer repeat hits, and the bound keeps the memory cost fixed.

## R8 lane `perf3`: what hedged reads cost on 500 polled devices

`python -m bench.hedge_fleet` (new). 500 devices, each with two local paths (gateway_root first,
miio_lan behind it), polled one after the other the way `UniHomeRuntime.async_poll_once` does. Fake
read latency per device class, seeded per device so every config sees the same delays:
steady 90 % (3 ms +-25 %, no stalls), tail 6 % (5 % of reads stall 80 ms), slow 4 % (30 % of reads
take 60 ms); miio 8 ms. 22 warm-up rounds, then 20 measured rounds = 10,000 polls per run, three
configs alternating, 3 runs, box load average 40 to 60. Raw: `python -m bench.hedge_fleet --json`.

| Config | reads sent (10,000 polls) | extra reads | hedges fired | CPU per poll, 3 runs (us) | median | extra CPU vs off |
| --- | --- | --- | --- | --- | --- | --- |
| `hedge_reads=False` | 10,000 | 0 | 0 | 383.6 / 412.4 / 381.5 | 383.6 | 0 |
| `hedge_tail_ratio=0` (always arm) | 10,190 | **1.9 %** | 190 | 424.6 / 571.1 / 444.5 | 444.5 | +15.9 % |
| default (tail-gated) | 10,127 | **1.27 %** | 127 | 398.2 / 438.6 / 381.9 | 398.2 | **+3.8 %** (pairs: +3.8, +6.4, +0.1) |

Hedges by device class (second run): always-arm 67 steady / 37 tail / 131 slow; tail-gated
**5 / 14 / 108**. The gate already keeps the hedge timer off steady paths; the 5 % extra reads
quoted in R5 was the cost of arming every read, now 1.3 %.

CPU unit costs (`--unit`, 2,000 reads x 3 alternating runs, same load, one device, the fake sleeps
are identical across the rows being compared):

| Read | CPU per read (us) | vs |
| --- | --- | --- |
| inline, 1 ms path | 235 | |
| hedge armed, never fires | 288 | **+52** |
| inline, 10 ms path | 365 | |
| hedge fires every read | 629 | **+265** |

Reading: an armed read costs about 52 us more, a fired hedge about 265 us more (a second task, a
second attempt, a cancel). The default config arms the 10 % of devices with a measured tail and
fires on 1.3 % of polls, so the router adds about 8 us per poll on average. On a 60 s poll
interval with 500 devices that is 0.012 % of one core (the whole poll path costs 0.33 %; with
always-arm it would be 0.05 %). Relative to the CPU of the poll itself the default is +2 to +4 %
(estimate 2.2 %, measured 3.8 %, run-to-run noise of the baseline here is +-4 %), well under the
real work of a poll that includes an I/O round trip of several ms. No device got an extra write:
only reads are hedged (`test_writes_never_hedged` in `tests/router/test_router.py` pins that).

Decision: the existing tail gate is already the "only devices whose path is slow" rule, so the
default stays. The R6 wording (hedge only when p95 > 3 x p50) was not applied: the hedge fires at
the path's p95, so it can only win while p95 is still normal and p99 is not. A device with a
stall share above 5 % has p95 equal to the stall and a hedge cannot beat it (the `slow` class
above: 108 hedges, none useful). A win-rate gate for those devices is the next step if the
108-hedge waste ever shows up on a real fleet; it needs a way to re-enable, so it is not done
here.

### perf3 hotspot 5: `UniHomeRuntime.options` deep-copied every default per entity

Fresh `python -m bench.scale --sizes 2000 --profile 25` (cProfile, after the name-match cache):
`copy.deepcopy` 584k calls, 1.1 s cumulative, almost all from `const.merged_options`. The
`options` property rebuilds the merged settings (deep copy of `DEFAULT_OPTIONS`, then the stored
ones) on every access, and entity setup read it twice per device (`hide_non_standard`,
`link_stats`). At 500 devices that was 2,004 merged copies, 0.36 s of 2.9 s setup CPU.
(`_plan_globals` in `customizes/apply.py`, 0.43 s at 500 devices, is the next one.)

Fix: `UniHomeRuntime.option(key, default)` answers from one cached merged view and rebuilds it only
when the stored options differ from the snapshot it was built from, so in-place edits are seen
too. Containers come back as copies. `entity.py` uses it for the two per-device reads; the
`options` property and every other caller are unchanged.

Equivalence (`tests/perf3/test_runtime_option.py`): hypothesis compares `option(k, d)` with
`options.get(k, d)` for random option dicts, after an in-place change and after replacing the
mapping; a nested in-place edit is seen; containers are copies; the merge runs once while nothing
changes; and the full entity set (unique id, class, enabled-by-default, category) of the fake
home is identical with the old and the new read for four option combinations.

`python -m bench.scale --sizes 500,2000 --idle 0.2`, 5 alternating before/after runs each (before =
main 17b4f0a in a second worktree), box load average 40 to 60, medians:

| Devices | setup CPU before | setup CPU after | change | RSS after setup | ready (wall, noisy) before / after |
| --- | --- | --- | --- | --- | --- |
| 500 | 679.8 ms | 597.6 ms | **-12.1 %** | 77.3 -> 76.4 MB | 992 / 996 ms |
| 2000 | 2769.9 ms | 2479.8 ms | **-10.5 %** | 131.6 -> 131.3 MB | 4148 / 3638 ms |

CPU per run (before / after, ms), 500: 947 733 668 680 635 / 602 627 590 598 579;
2000: 2770 3256 2682 2603 2830 / 2822 2480 2524 2243 2310. Wall time swings with the load, so
the CPU column is the number to read.

### perf3: gate

`python -m bench.gate` with this branch: 37 ok, 0 failed. The idle wake-up cap stays at 3.0
(`scale.50.push_only_wakeups_per_s` 2.66; baseline 2).
