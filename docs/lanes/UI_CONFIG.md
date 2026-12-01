# User decisions 2026-12-01 (latest wins)

## 3. UniHome is a Home Assistant (HAOS) integration  <- latest, overrides 1
User: 「这是个haos的集成,这样才能够方便接入所有设备」.
* The product is `custom_components/unihome`, installable by HACS, running the WHOLE
  stack inside HA: bus + all transports + router + core Hub, in HA's event loop.
  No separate daemon is needed for HA users.
* Devices become HA entities directly from the core entity descriptions.
* The standalone daemon (`unihome/daemon/`) stays only as an optional non-HA runner,
  reusing the same stack builder. It has NO UI of its own and is low priority.

## 1. One interface (adjusted by 3)
* The ONLY UniHome UI is one sidebar panel that the integration registers inside HA
  (`custom_components/unihome/frontend/`: vanilla `unihome-panel.js` web component,
  no build step, < 150 KB), talking to HA's WebSocket API through commands the
  integration registers (`unihome/devices`, `unihome/status`, `unihome/cloud_login_start`,
  `unihome/cloud_login_poll`, `unihome/root_detect`, `unihome/root_plan`,
  `unihome/root_execute` (needs confirm word), `unihome/settings_get`, `unihome/settings_set`,
  `unihome/logs`, and a subscription `unihome/subscribe` for live updates).
* The panel covers: devices + per-device path and latency, cloud login (QR / OAuth),
  rooted-gateway wizard (dry-run plan; real run only after the user types the confirm word),
  xiaomihub link, central hub link, BLE bindkeys, logs, settings.
* No options flow with many fields. No CLI-only or LuCI-only feature.
  Chinese first, English too.

## 2. Simplest config
* Config flow: one step. Choose "cloud login" (QR code) or "local only". Nothing else.
* Auto-detect, read-only and safe: xiaomihub MQTT on its known host/ports, central hub
  via mDNS browse (HA zeroconf; browse only, never advertise), rooted gateways via the wizard.
* One cloud login fills in: device list, rooms (-> HA areas), miio tokens, bindkeys,
  central-hub client cert. The user never types a token.
* Every setting has a default; settings live in the config entry `options` and are edited
  only from the panel. Transports turn on by themselves when their source is found.
