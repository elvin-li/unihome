# Contract requests from lane `daemon`

No change to `types.py`, `bus.py` or `transports/base.py` is needed. The daemon only
**assumes** the following integration surface, all imported lazily in
`unihome/daemon/integration.py` (a mismatch gives a readable `StackUnavailable` error and the
daemon is fully tested with fakes). Integrator: please confirm or tell me the real names.

1. Each transport package exposes `create_transport(kind: TransportKind, bus: EventBus, options: dict) -> Transport`
   (`unihome.transports.{xiaomihub,gateway_root,central_mips,miio_lan,cloud}`; `cloud` serves CLOUD_MQTT and CLOUD_HTTP).
2. `unihome.router.TransportRouter(bus, transports: list[Transport], priorities: dict[TransportKind, int])`.
3. `unihome.core.hub.Hub(bus, router)` with async `start()`, `stop()`, `list_devices()`, `get_props()`,
   `set_props()`, `call_action()`.
4. Optional on the hub: `entities_for(DeviceInfo) -> list[EntitySpec | dict]` (fields in
   `unihome/daemon/entities.py::EntitySpec`; core may return plain dicts), `health() -> list[TransportHealth]`,
   `latency() -> dict[str, dict]` (keys `p50_ms`, `samples`, ...).
5. `unihome.transports.gateway_root.build_root_plan(host: str, model: str) -> list[str]` (pure, offline,
   returns human readable dry-run steps). Without it `unihome root-plan` prints a generic plan.
6. Event semantics used: bus `PROP` (PropValue, code 0 = ok), `AVAILABILITY` `(did, online, kind)`,
   `DEVICES` `(kind, list[DeviceInfo])` which triggers a device re-sync.
