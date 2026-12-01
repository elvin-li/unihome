# UniHome

Local-first, lowest-latency smart-home control for Home Assistant. One integration, one sidebar page, one-step setup.

UniHome merges the strengths of three projects with our own local hub work:

| Source | What UniHome uses | License handling |
| --- | --- | --- |
| [AlexxIT/XiaomiGateway3](https://github.com/AlexxIT/XiaomiGateway3) | rooted gateway access, Zigbee/BLE/Mesh decoding | MIT, vendored parts in `third_party/xg3/` |
| [al-one/hass-xiaomi-miot](https://github.com/al-one/hass-xiaomi-miot) | MIoT spec to entity mapping, miio LAN, cloud | Apache-2.0, vendored parts in `third_party/miot/` |
| [XiaoMi/ha_xiaomi_home](https://github.com/XiaoMi/ha_xiaomi_home) | protocol facts for OAuth cloud, cloud MQTT, central hub local link | clean-room: no code copied |
| [elvin-li/xiaomihub](https://github.com/elvin-li/xiaomihub) | local standby hub, BLE / Mesh 2.0 gateway | ours |

## How a command travels

UniHome picks the fastest healthy path for each device and falls back by itself:

1. Local xiaomihub (direct link)
2. Rooted gateway or router hub
3. Central hub local TLS link
4. miio LAN (UDP, batched)
5. Cloud push, then cloud request

## Status

Under active development. See `docs/ARCHITECTURE.md` and `docs/OPT100H.md`.

## Upstream sync

`scripts/upstream_sync.py` compares each upstream against the commit we last synced (`third_party/UPSTREAMS.json`).
A daily GitHub Action opens an issue when watched files change.

## Safety

Rooting a device is never automatic. The panel shows the exact plan first; it runs only after you type the confirm word.
UniHome never announces itself as a hub on your network.
