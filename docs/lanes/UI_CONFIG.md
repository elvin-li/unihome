# User decision 2026-12-01: ONE interface, all features, simplest config

## One interface
* The ONLY UI is the UniHome web panel served by the daemon (`unihome/daemon/web/`, one
  port, default 8099). In HAOS the same panel is the add-on's ingress sidebar panel.
  No second UI anywhere: no HA options flow, no separate LuCI/geek page, no CLI-only feature.
* The panel covers everything: devices + live control, rooms, transport status and
  latency per device, cloud login (QR code / OAuth), rooted-gateway wizard (shows the
  dry-run plan, real run only after the user types the confirm word), xiaomihub link,
  central hub link, BLE bindkeys, logs, settings.
* Static, no build step: one `index.html` + one ES module JS + one CSS, vanilla, < 150 KB,
  served by aiohttp. Live updates over one WebSocket `/api/ws`. Chinese first, English too.
* The HA integration (`custom_components/unihome`) is a thin client of the daemon over
  that WebSocket/HTTP API: it creates entities, nothing else. Config flow = zero fields
  when the daemon is auto-found (HA add-on hostname, zeroconf `_unihome._tcp`, or
  127.0.0.1:8099); one URL field only as fallback. No options flow; it links to the panel.

## Simplest config
* Zero required fields. First start works with an empty config.
* Auto-detect, read-only and safe: xiaomihub MQTT on loopback/configured host, central hub
  via mDNS browse (browse only, never advertise), rooted gateways via the wizard.
* One cloud login fills in: device list, rooms, miio tokens, bindkeys, and the central hub
  client cert. The user never types a token.
* Every setting has a default. Settings are edited in the panel and stored by the daemon
  in ONE file `/config/unihome.json` (atomic write, 0600). YAML is not needed; drop the
  hand-written YAML parser if one exists, keep JSON plus env overrides.
* Transports turn on by themselves when their source is found; the user can switch one off
  in the panel.
