# Central hub (中枢网关) local protocol: confirmed facts

Status: cross-checked on 2026-12-01 against the protocol code of ha_xiaomi_home
v0.5.0 (`miot_mips.py`, `miot_mdns.py`, `miot_client.py`, `miot_cert`/`miot_cloud.py`,
`const.py`). Only facts are recorded here: names, numbers, byte layouts. UniHome's code is
its own (`unihome/transports/central_mips/`). Code that relies on one of these facts says
"Hub protocol fact (docs/central-protocol.md)" (the R4 `PARITY(xh)` markers were cleaned up in R5).

Items marked **fixed in R4** were wrong in UniHome before this round.

## 1. Discovery (mDNS)

| Fact | Value |
|---|---|
| Service type | `_miot-central._tcp.local.` |
| Port | from SRV (8883 in practice) |
| Address | first IPv4 address of the SRV target |
| TXT | one key `profile`, base64 |
| Re-query | the reference client re-browses every 600 s and asks for service info with a 5 s timeout |
| Removal | mDNS "removed" is ignored; the MQTT link is left to fail on its own |

`profile` decoded (23 bytes) — **fixed in R4** (UniHome read byte 0 as role and a u32 DID):

| Bytes | Meaning |
|---|---|
| `[1:9]` | hub DID, unsigned 64-bit big-endian, written as a decimal string |
| `[9:17]` | home group id; `bytes[9:17][::-1].hex()` equals the cloud home's `group_id` |
| `[20] >> 4` | role; only `1` (primary hub) accepts app clients |
| `([22] >> 1) & 1` | hub runs the MQTT suite; must be 1 |

The reference client keys hubs by `group_id` (one hub per home) and connects only when
`role == 1 and suite_mqtt`. Bytes `[0]` and `[17:20]` are not used upstream; UniHome keeps
`[17:20]` as a tie-break only. Config `central_mips.group_id` selects a home's hub.

## 2. Transport

| Fact | Value |
|---|---|
| MQTT version | **5** (clean start) — **fixed in R4**, was 3.1.1 |
| Keepalive | 60 s — **fixed in R4**, was 30 |
| QoS | **2** for every publish and subscribe — **fixed in R4**, was 0/1 |
| TLS | client cert + key, CA = Mijia CA; peer chain verified, hostname not checked |
| Client id | the integration's persistent 64-bit random id (`virtual_did`, decimal string), the same id that goes into the cert CN |
| Reconnect | first retry at once, then 6 s, doubling, capped at 60 s; reset on a good connect — **fixed in R4** (was 1..60 s) |
| Request timeout | 10 s — **fixed in R4**, was 5 s |

## 3. Message frame

Every MQTT payload in both directions is a MIPS frame, **not JSON** — **fixed in R4**
(UniHome sent `{"id","ret_topic","payload"}` JSON).

A frame is a run of records `u32 length (LE) | u8 type | value[length]`:

| Type | Field | Value |
|---|---|---|
| 0 | id | u32 little-endian (length 4) |
| 1 | reply topic | UTF-8 + NUL (length counts the NUL) |
| 2 | payload | JSON text + NUL |
| 3 | sender | `local` + NUL on requests from an app client |

Writer order upstream: id, sender, reply topic, payload. Readers must accept any order and skip
unknown types. Ids start at a random u32 and increase by one, wrapping at 2^32−1.

## 4. Topics

| Purpose | Topic |
|---|---|
| Request | publish `master/<method>`, frame reply topic `<cid>/reply` |
| Reply | `<cid>/reply`, frame id = request id |
| Subscribed on every connect | `<cid>/#` and `master/appMsg/devListChange` |
| Enable property push for a device | subscribe `master/appMsg/notify/iot/<did>/property/#` (or `/<siid>.<piid>`) |
| Enable event push | subscribe `master/appMsg/notify/iot/<did>/event/#` (or `/<siid>.<eiid>`) |
| Property push arrives on | `<cid>/appMsg/notify/iot/<did>/property/<siid>.<piid>` |
| Event push arrives on | `<cid>/appMsg/notify/iot/<did>/event/<siid>.<eiid>` |
| Device list change arrives on | `<cid>/appMsg/devListChange` |

**Fixed in R4**: UniHome subscribed `<cid>/appMsg/notify/...` directly. The hub uses the
`master/...` subscription as the switch that starts forwarding; `<cid>/#` then receives it.
Push subscriptions are made only for devices with `pushAvailable` true.

## 5. Methods and payloads

| Method | Request payload | Reply payload |
|---|---|---|
| `proxy/getDevList` | `{"info": ["name","model","urn","online","specV2Access","pushAvailable"]}`, optional `"filter": {"did": [..]}` | `{"devList": {"<did>": {name, model, urn, online, specV2Access, pushAvailable}}}` |
| `proxy/get` | `{"did","siid","piid"}` | `{"value": ..}` (plus did/siid/piid) or `{"error": {"code","message"}}` |
| `proxy/rpcReq` set | `{"did", "rpc": {"id", "method": "set_properties", "params": [{"did","siid","piid","value"}]}}` | `{"result": [{"did","code"}]}` or `{"error": {..}}` |
| `proxy/rpcReq` action | `{"did", "rpc": {"id", "method": "action", "params": {"did","siid","aiid","in": [..]}}}` | `{"result": {"code", "out": [..]}}` or `{"error": {..}}` |
| `proxy/getMijiaActionGroupList` | `{}` | `{"result": [..]}` (hub-local scenes) |
| `proxy/execMijiaActionGroup` | `{"id": "<scene id>"}` | `{"result": {..}}` or `{"error": {..}}` |

Notes:

* **There is no `proxy/set`** — **fixed in R4**. Sets go through `proxy/rpcReq`.
* One property per set request; the reply carries exactly one result whose `did` must match.
* The top-level `did` in rpc requests is needed for routing.
* Device-list paging: none. The hub answers the whole list in one reply. The reference client
  never pages; it narrows with `filter.did` after a change push. UniHome's MQTT reader accepts
  packets up to 4 MiB.
* A device-list entry without `name`, `urn` or `model` is skipped.
* A device is controlled through the hub only when `online` and `specV2Access` are true; push
  through the hub only when `pushAvailable` is true.
* `devListChange` payload: `{"devList": ["<did>", ..]}`. The client then asks `getDevList` with
  `filter.did` = those dids; a named did missing from the answer has left the hub. The reference
  client delays a full re-read by 3 s after a reconnect.
* Reads: the reference client serialises reads per device (a 0.1 s queue). UniHome holds a
  per-device lock and runs different devices in parallel.
* Push body: property `{"did","siid","piid","value"}`; event `{"did","siid","eiid","arguments": [..]}`
  (`arguments` may be missing; treat as `[]`).
* Timeout: the reference client reports a request with no reply as code `-10006`.

## 6. Client certificate

See `unihome/transports/central_mips/certs.py` and `unihome/transports/cloud/account.py`.

| Fact | Value |
|---|---|
| CSR | Ed25519 key, subject C=CN, O=Mijia Device, CN = `mips.<uid>.<sha1(virtual_did)>.2` |
| Issued by | cloud `get_central_cert` with the CSR |
| Renewal | when less than 3 days (`3600*24*3` s) are left; the next check is scheduled at `remaining − 3 days` |
| After renewal | the reference client keeps running hub clients; UniHome reconnects with the new cert (see `cert renewal` below) |

## 7. miio LAN push (P1-4), for comparison

Facts from the LAN path (`miot_lan.py`); UniHome's code is
`unihome/transports/miio_lan/push.py` and `transport.py`.

| Fact | Value |
|---|---|
| Probe | 32 bytes: `21 31 00 20`, 12 × `ff`, `MDID`, subscriber id u64 BE, 4 × `00` |
| Scan | broadcast probe to 255.255.255.255:54321, every 5 s doubling to 45 s (UniHome does not broadcast; it probes the devices it knows) |
| Probe reply with sub state | `[16:20]="MSUB"`, `[20:24]` u32 update_ts, `[24:27]="PUB"`, `[27]` state, `[28]=0xfe` wildcard support |
| Re-subscribe when | wildcard and state in {0, 1, 4} and update_ts ≠ ours (UniHome also when it holds no subscription) |
| Subscribe | `miIO.sub` `{"version":"2.0","did":"<subscriber id>","update_ts":<unix s>,"sub_method":"."}` → `result.code == 0` |
| Unsubscribe | `miIO.unsub`, same params with the old ts |
| Uplink | `properties_changed` (list of {did,siid,piid,value}); `event_occured` [sic] ({did,siid,eiid,arguments}) |
| Ack | `{"id":<same>,"result":{"code":0}}`; (did,id) resent within 5 s is acked, not delivered |
| Keepalive | 20 s, 40 s, then 50 s (±10 %) while answering; then 3 probes 5 s apart; silence = offline, push lapsed |
| Header did | u64 at `[4:12]` (u32 `[8:12]` in practice) |
| Packet source port | replies not from port 54321 are ignored upstream |
| Subscriber id | the same persistent install id as the central hub client id |
| Option | upstream default off ("enable subscribe"); UniHome HA option `lan_subscribe`, default on |
| Not ported | upstream's "unstable device" damping (10 online/offline flips within 120 s delay the next online by 300 s) |
