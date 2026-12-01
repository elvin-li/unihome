# cloud lane: contract notes

No blocking change needed. Two requests for the integrator:

1. `Transport.can_reach` is used only for control routing. `CloudMqttTransport` is push only,
   so it returns False and raises `NotSupported` for get/set/action. If the router also wants
   to know which devices a push transport covers, add e.g. `def push_covers(did) -> bool`
   to the ABC. Workaround now: `CloudMqttTransport.watched`.
2. `AccountSnapshot` (unihome/transports/cloud/account.py) is the one-login result the web
   panel and the other lanes consume (miio tokens -> miio_lan, bindkeys -> ble,
   central cert -> central_mips, rooms -> core). If it should be a shared type, move it to
   `unihome/core/types.py`; the field names can stay as they are.
