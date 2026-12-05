# ZhongHong (中宏/中弘) VRF gateway platform

`unihome/platforms/zhonghong/` connects UniHome directly to a ZhongHong central
air-conditioning gateway over local Ethernet. Each indoor unit on the gateway's VRF bus
becomes one HA `climate` entity.

## Setup

Panel → Settings → **ZhongHong 空调网关**: type the gateway IP. There is no discovery and
no LAN scan; it stays off until an address is entered.

Two local binary transports are supported:

* **UDP 43708 (default, recommended)**: works on every Keil-EWEB firmware, including
  local-only B17 builds (`41.xx`) where TCP 9999 is disabled, with sub-millisecond LAN
  round-trip (`~0.3–0.8 ms`) and no single-client TCP lock-out. Auto-detects gateway
  address `0` vs `1` during handshake.
* **TCP 9999**: one persistent TCP socket for firmwares with the TCP push server enabled.
  If Home Assistant's legacy `zhong_hong` TCP integration is connected to the same gateway,
  disable that one before using TCP 9999 so the two do not fight for the single socket.

Leaving port at `0` in Panel Settings selects the protocol default (`43708` for UDP, `9999`
for TCP). Raw `options["platforms"]["zhonghong"]` overrides the panel section.

## Behaviour

* **UDP session (`ZhongHongUdpClient`)**: opens one connected UDP socket, handshakes with
  `0xB0` (16-byte hardware UID), `query_bus` (`0x50 0x02`) and `query_all` (`0x50 0xFF`),
  learns the gateway's real address byte (`0` on B17), then syncs all units with one 7-byte
  `query_all` datagram every `1.0 s` (`~72 B/s` total) while accepting unsolicited frames
  at any time.
* **TCP session (`ZhongHongClient`)**: one persistent socket per gateway; asks for the bus
  list and all statuses once, then relies on pushes plus a 60 s idle health probe.
* **Write pacing & optimistic confirmation**: consecutive writes (`0x31..0x35`) are spaced
  by `100 ms` so multi-property updates (`ON` + `MODE` + `TARGET`) do not overrun the
  gateway's 4800 bps VRF UART queue. Writes publish optimistically at once and wait for the
  gateway's 7-byte echo (`0.3 ms` on UDP; 3 s timeout). No echo restores the previous value
  and returns code `-2`. Within an 8 s confirmation window, stale status frames are ignored;
  after 8 s the unit's actual reported state wins.
* **Availability**: bus-list online byte `0x01` marks units online and `0x02` marks VRF-bus
  offline units unavailable. Short link drops keep availability inside a 30 s grace window.
* **Path Health**: instance `zhonghong:<host>:<port>` (panel `label="zhonghong"`, shown as
  **中弘空调网关**), with connected/error state, last error type, and RTT EWMA from probes
  and write echoes.

## Protocol facts (clean room + hardware verified)

Learned from the public V2.37 wire specification, `zhong-hong-hvac` 1.0.21 (Apache-2.0),
Home Assistant's `zhong_hong` platform (Apache-2.0), and live verification against a B17
Toshiba VRF gateway (`Keil-EWEB/2.1`, firmware `41.03.00.00.002`). Nothing is vendored
under `third_party/`.

* Frame: `gateway, function, control, count, payload…, checksum`; checksum = sum of all
  previous bytes mod 256 (verified against live B17 frames).
* `FF B0 00 00 00 00 AF` on UDP 43708 returns the gateway's 16-byte hardware UID.
* `0x50` status:
  * `0x01` one unit, `0x0F` several, `0xFF` all → `count` records of 10 bytes:
    `outdoor, indoor, power (bit 0), target °C, mode, fan, room °C, error, swing, flags`.
  * `0x02` bus list → `count` records of 3 bytes: `outdoor, indoor, online` (`0x01` online,
    `0x02` offline).
* Writes: `0x31` power (`1`/`0`), `0x32` target temperature (`16–32 °C`), `0x33` mode,
  `0x34` fan speed, `0x35` swing/louvre; value in `control`, `count = 1`, payload =
  `outdoor, indoor`. Single-unit writes are echoed byte for byte.
* Modes: `0x00` Auto, `0x01` Cool, `0x02` Dry, `0x04` Fan, `0x08` Heat.
* Fan speeds: `0x00` Auto, `0x06` Breeze, `0x04` Low, `0x05` Medium Low, `0x02` Medium,
  `0x03` Medium High, `0x01` High.
* 2-byte TCP keepalive frames (`0x12 0x34`) and reflected `query_all`/`query_bus` requests
  are stripped cleanly without counting as `dropped_bytes`.

## B17 firmware and LCD backlight

On 2026-12-04, the Toshiba B17 product information page reported firmware
`41.03.00.00.002`. Read-only queries over UDP 43708 returned six indoor units, all online.
The gateway's Web settings exposed no LCD or backlight setting. The LAN protocol above
controls indoor units. No command for the gateway's own LCD has been verified.

The [B17 upgrade FAQ](https://zhonghongtech.cn/faq-detail.php?id=174) describes submitting
the upgrade through WeChat and then power-cycling the gateway. The
[upgrade form](https://admin.zhonghongtech.cn/weixin/upgradeGw) selects a device and firmware
options. It exposes no direct package link. The local product page's download action
returned HTML, and no firmware image was obtained.

ZhongHong also publishes a separate
[Modbus TCP-server protocol](https://www.zhonghongtech.cn/ueditor/php/upload/file/20220103/1641174594164110.pdf).
The read-only check used the existing UDP protocol. Modbus availability on this firmware
and the Toshiba equipment-bus commands were not verified.

## Tests

`tests/zhong1/` runs everything against loopback TCP and UDP fake gateways
(`fake_gateway.py`, `127.0.0.1`, hand-written frames). Nothing connects to any LAN host.
