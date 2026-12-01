# Contract notes from lane `sec` (R2)

No change to the binding contract files is needed. These are API changes in
modules lane `sec` owns that other lanes must follow.

## 1. gateway_root root flow (S1, S2, S3, S5) -> lane hap0 (`custom_components/unihome/wizard.py`, `tests/ha/`)

* `RootManager.plan(device, *, reveal_token=False, model_class=None, pubkey=None)` raises
  `ValueError` when `device.ip` is not an IP literal, the token is not 32 hex characters,
  or the public key is not one OpenSSH key line.
* `RootStep` has two new fields: `where: "host" | "device"` and `argv: tuple[str, ...]`.
  The miIO step that opens telnet/ssh is a host step (`where="host"`, run as an argv list,
  no shell). `command` stays as its display form, with `<token>` redacted.
* `RootManager.enable(..., host_runner=None, model_class=None, pubkey=None)`: a plan with host
  steps is refused when `host_runner` is None (no implicit exec). Pass
  `unihome.transports.gateway_root.root.LocalExecRunner()` for the real run. Host steps run
  first; the device `runner` is connected only after them. `RootResult.results` lists host
  results first, then device results.
* A plan without a token, or without an IP, now refuses to run (`plan.blockers`), instead of
  sending a placeholder.
* The `/tmp/uh.pub` steps are gone. Without `pubkey` the key step is manual. With `pubkey`
  the key is validated and written by a shell-quoted `echo` on the device.
* `panel.execute(host, profile=None, confirm="", *, model, did, token, pubkey, runner,
  runner_factory, host_runner, username, password)` rebuilds the plan server-side. A plan
  dict may still be passed as `host`; only `host/model/did/model_class/profile` are read and
  its `steps` are ignored. It uses `LocalExecRunner` by default.
* Breaks `tests/ha/test_websocket.py::test_root_wizard_detect_plan_execute`: it asserts the
  token reaches the DEVICE runner (`runner.commands[0]`). After S5 the token goes only into the
  host argv. Fix in wizard.py: `mgr.enable(device, ..., runner=runner, host_runner=<injectable,
  default LocalExecRunner()>)`, and in the test inject a fake host runner and assert the token
  is in its argv and not in any device command.

## 2. HTTP API (S7) -> lanes wire / daemon callers

`HttpApi.start()` raises `ConfigError` when `http.host` is not loopback and `http.token` is
empty. Callers that bind `0.0.0.0` must set a token.

## 3. Behaviour changes other lanes should know

* S8: `OAuthClient.exchange_code(code, state=...)` now raises `AuthError` unless `state`
  equals the one issued by the last `authorize_url()`; the state is single use.
  `cloud/login.py` already passes it.
* G1: `AsyncMqttClient.on_close(cb)` (gateway_root) fires once on an unexpected close.
  `GatewayRootTransport.can_reach()` is False while the broker is down; devices get
  `AVAILABILITY (did, False)` and come back `True` after the backoff reconnect.
* G2: `GatewayRootTransport.set_props` returns `code=-704001` (timeout) when the gateway sends
  no echo, instead of an optimistic `0`.
* G3: `GatewayRootConfig.cache_ttl` (default 30 s, 0 disables the cache). Lane wire may pass it
  from transport options in `unihome/stack.py`.
* S9: `cloud/mqtt_client.py` got only a `MAX_PACKET` (1 MiB) check in `read_packet`; lane fix
  owns the rest of that file.
