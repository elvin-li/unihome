# xhub contract notes (no contract change required)

1. **Virtual sensor service.** MiBeacon values from the hub have no siid/piid. xhub
   exposes them as `siid=90`, piid per `unihome.transports.xiaomihub.protocol.SENSOR_PIIDS`
   (temperature 1, humidity 2, battery 3, illuminance 4, opening 5, occupancy 6,
   no_motion_seconds 7, moisture 8, smoke 9, action 10, rssi 11). If the `ble` lane
   defines a standard mapping, core may want to translate; xhub does not need it changed.
2. **DID learning.** The hub only publishes `xh_<sha1(did)[:10]>`. xhub listens on the
   `DEVICES` bus topic from other transports and calls `register_dids()` itself, so the
   router/daemon only need to start cloud/central before or alongside xhub. No action
   required beyond publishing `DEVICES`.
3. **Panel/status.** `XiaomiHubTransport.status()` -> `{state, broker, hub_http,
   bridge_online, hub_bridge_connected, nodes, error}`, state in
   `searching | connected | hub_offline | auth_required | stopped`. The `ha` lane can use it for
   the "xiaomihub link" card. Credentials (`username`, `password`) are the only options the
   user may ever need to enter, and only on `auth_required`; HA's own MQTT credentials can be
   passed in `XhubConfig.from_dict`.
