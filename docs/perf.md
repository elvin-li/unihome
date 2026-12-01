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
