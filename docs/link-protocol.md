# xiaomihub link protocol, version 1

The link is the preferred channel between UniHome and a local xiaomihub. It
replaces the broker hop of the MQTT path with one direct, persistent stream
that carries commands, answers and pushes in both directions.

* Client: `unihome/transports/xiaomihub/link/` (`LinkedXiaomiHubTransport`).
* Reference server: `tests/link/refserver.py`. The xiaomihub side does not
  exist yet; adding it to that repo is a separate change that needs the
  user's approval.
* The MQTT path (`XiaomiHubTransport`) stays as the automatic fallback.

## 1. Transport

The client tries these endpoints in order and uses the first that completes
the handshake. No configuration is needed for the same-host case.

1. **Unix stream socket** on the same host. Default paths:
   `/var/run/xiaomihub/link.sock`, then `/tmp/xiaomihub/link.sock`. The client
   only tries a path that exists and is a socket. Access control is the file
   mode of the socket and its directory (the server should use `0660` or
   tighter inside a `0750` directory).
2. **TCP**, default port `18089` (the hub HTTP panel is on `18088`), with
   `TCP_NODELAY`. Hosts in order: `127.0.0.1`, the configured `host` hint, then
   the host the MQTT fallback found the hub's broker on.
3. **MQTT** fallback while no link is up (see section 6).

One connection carries everything. There is no request/connection-per-call.

## 2. Framing

```
frame  = varint(len) | type:u8 | varint(seq) | body?
```

* `len` counts the bytes after the length prefix: `type`, `seq` and `body`.
  `1 <= len <= 1 MiB`; anything else is a protocol error and closes the stream.
* `varint` is unsigned LEB128 (7 bits per byte, low group first, high bit = more).
* `seq` is chosen by the sender of a request, `1..2^28-1`, wrapping. An answer
  (`RESULT`, `PONG`, or `ERROR`) carries the `seq` of its request. Pushes and
  handshake frames use `seq = 0`.
* `body` is absent or exactly one encoded value (section 3).
* Requests may be pipelined. Answers may come back in any order; match by `seq`.

## 3. Value encoding

One tag byte, then data. Big-endian where fixed width.

| tag | meaning | data |
| --- | --- | --- |
| `0x00` | null | none |
| `0x01` | false | none |
| `0x02` | true | none |
| `0x03` | int | zigzag varint, 64-bit signed range |
| `0x04` | float | IEEE-754 binary64 |
| `0x05` | string | varint byte length, UTF-8 |
| `0x06` | bytes | varint length, raw |
| `0x07` | list | varint count, then count values |
| `0x08` | map | varint count, then count (string key, value) pairs |
| `0x40..0x7F` | small int | value `0..63` in the low 6 bits |

Limits: nesting depth 16, at most 65536 items per list or map. Decoders reject
unknown tags, truncated data, invalid UTF-8, non-string map keys and trailing
bytes.

## 4. Frame types

| type | name | dir | body |
| --- | --- | --- | --- |
| `0x01` | HELLO | C->S | `[version=1, client_name, client_nonce(bytes16), features=0]` |
| `0x02` | WELCOME | S->C | `[version, server_name, server_nonce(bytes16), auth_required, server_proof\|null]` |
| `0x03` | AUTH | C->S | `[client_proof\|null]` |
| `0x04` | READY | S->C | `[flags=0]` |
| `0x05` | PING | both | none; answered by PONG with the same `seq` |
| `0x06` | PONG | both | none |
| `0x08` | BYE | both | none; sender closes after it |
| `0x10` | SUB | C->S | none; answered by RESULT = snapshot, then pushes start |
| `0x12` | PROPS | S->C push | `[[ref, siid, piid, value], ...]` |
| `0x13` | EVENT | S->C push | `[ref, siid, eiid, [arg_map, ...]]` |
| `0x14` | AVAIL | S->C push | `[[ref, online], ...]` |
| `0x15` | DEVICES | S->C push | full device list (replaces the previous one, refs may change) |
| `0x16` | BRIDGE | S->C push | `[online]`: the hub's own radio/mesh side is up |
| `0x20` | GET | C->S | `[[dev, siid, piid], ...]` -> RESULT `[[value, code], ...]` |
| `0x21` | SET | C->S | `[[dev, siid, piid, value], ...]` -> RESULT `[code, ...]` |
| `0x22` | ACTION | C->S | `[dev, siid, aiid, [in...]]` -> RESULT `{"code": int, "out": [...]}` |
| `0x7E` | RESULT | S->C | answer body, depends on the request |
| `0x7F` | ERROR | both | `[code, message]`; `seq` of the failed request, or 0 = fatal, then close |

Types `0x07`, `0x09..0x0F`, `0x11`, `0x17..0x1F` and `0x23..0x7D` are reserved. A
server answers an unknown request type with `ERROR` code 4 and keeps the
stream open. A client ignores unknown push types.

### Devices and refs

The snapshot (RESULT of SUB) is a map:

```
{"bridge_online": bool,
 "devices": [[ref, did, model, name, protocol, online, extra_map], ...],
 "props":   [[ref, siid, piid, value], ...]}
```

`ref` is a small int the server assigns per connection, so pushes cost a byte
or two per device instead of the DID string. `did` is the real Xiaomi DID.
`protocol` is `mesh`, `ble`, `zigbee`, ... `online` is bool or null. In
requests, `dev` is either a `ref` (int) or a DID (string).

Mi BLE sensor readings that have no MIoT siid/piid use the same virtual service
as the MQTT path: `siid 90`, piids as in `unihome/transports/xiaomihub/protocol.py`.

### Result codes

Per-prop and action codes are MIoT style: `0` ok, negative = failure. Values
used by the reference server: `-4001` no value yet, `-4003` not writable,
`-4004` unknown device. A server should answer SET only after it has handed
the command to the device (or knows it failed), so `0` means more than
"queued", unlike the MQTT path.

Frame-level `ERROR` codes: 1 protocol, 2 auth, 3 version, 4 unknown type,
5 bad request, 6 busy, 7 internal.

## 5. Handshake and authentication

```
C: HELLO   [1, name, cn, 0]
S: WELCOME [1, name, sn, auth_required, sp]     sp = HMAC-SHA256(K, "xhl1-server" | cn | sn)  if S has a key
C: AUTH    [cp]                                 cp = HMAC-SHA256(K, "xhl1-client" | sn | cn)  if C has a key
S: READY   [0]           or ERROR [2, "..."] and close
```

`cn` and `sn` are 16 random bytes, fresh per connection. `K` is a shared
secret (UTF-8 bytes of `LinkConfig.key`).

* A server with a key MUST set `auth_required = true` on TCP. On the Unix
  socket it may rely on file permissions and set it to false.
* A client with a key MUST verify `sp` and abort when it is missing or wrong,
  so a process squatting on the port cannot impersonate the hub.
* A client without a key aborts when `auth_required` is true.
* Keys, proofs and nonces are never logged.

The stream itself is not encrypted. TCP mode is meant for a trusted LAN
segment; the HMAC stops impersonation and unauthenticated control, not
eavesdropping. TLS can be layered later without changing frames.

## 6. Liveness and channel switching

* Keepalive: when nothing arrived for `keepalive_s / 2` (default 15 s), the
  client sends PING. After `2 x keepalive_s` of silence it closes and reconnects.
* Reconnect backoff: 0.2 s doubling to 30 s, with jitter.
* Start: the link gets `first_wait_s` (0.5 s). If no link is up by then, the
  MQTT fallback starts and the link keeps retrying in the background.
* Link comes up while MQTT is active: the link snapshot becomes the state, then
  the MQTT session is closed (make before break). Availability only changes
  where the link disagrees.
* Link drops: MQTT starts at once, already taught the real DIDs the link knew.
  Devices stay online for `failover_grace_s` (3 s); after that every device the
  MQTT path cannot reach is published offline.
* Only the active channel reaches the shared bus, and every message on it has
  `source = TransportKind.XIAOMIHUB`. A command that fails because the link
  dropped mid-request is retried on MQTT when MQTT is already connected,
  otherwise it raises `TransportError` so the router can fail over.

## 7. Size and latency

Bytes on the wire for one mesh switch command (`siid 2, piid 1, true`), DID ref 3:

| | link | MQTT path |
| --- | --- | --- |
| command | 11 B (SET) | 139 B (PUBLISH, topic + JSON) |
| answer | 6 B (RESULT) | none; only the state push confirms |
| state push | 11 B (PROPS) | 72 B (PUBLISH `.../state` JSON) |

`set_props` round trip on loopback, `.venv/bin/python -m tests.link.bench -n 3000`
(reference link server vs the in-process fake broker + hub emulator from
`tests/xhub/fakes.py`), three runs on the dev Mac:

| channel | p50 ms | p99 ms |
| --- | --- | --- |
| link-unix | 0.10 - 0.13 | 0.56 - 0.91 |
| link-tcp | 0.16 - 0.20 | 0.64 - 0.91 |
| mqtt, confirmed by state push | 0.21 - 0.31 | 0.44 - 3.6 |
| mqtt, publish only (no answer) | 0.016 | 0.07 - 0.15 |

The fake broker is in the same process and does no work, so these numbers
show client and protocol overhead only. With a real broker the MQTT path adds
a second process hop each way (client -> broker -> hub, and back) and the
JSON encode/parse on the hub; the link has one hop and no JSON. The
publish-only row is fast because it waits for nothing: code 0 there means
"handed to the broker", not "the hub applied it".
