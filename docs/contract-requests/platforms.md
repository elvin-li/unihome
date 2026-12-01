# Contract requests from lane `platforms`

1. **Entry points.** Add to `pyproject.toml` so installed plugins and the built-in
   Aqara platform load the same way:

   ```toml
   [project.entry-points."unihome.platforms"]
   aqara = "unihome.platforms.aqara:platform"
   ```

   Until then `unihome.platforms.registry.BUILTIN_PLATFORMS` loads Aqara directly.

2. **TransportKind for platform LAN paths.** The router has no kind for non-MIoT LAN
   protocols. The Aqara LAN transport (lumi UDP 9898) uses `TransportKind.MIIO_LAN`
   for now, so it shares miio's priority (40), breaker and timeout settings.
   Request: add `TransportKind.PLATFORM_LAN` (priority ~40), or `AQARA_LAN`.
   The rooted Aqara path uses `GATEWAY_ROOT` and the cloud stub `CLOUD_HTTP`; both fit.

3. **Stack wiring.** `unihome/stack.py` should accept an optional `platforms` options key
   (`{name: {"enabled", "transports": {spec: dict | [dict]}}}`) and call
   `unihome.platforms.build_platform_transports(default_registry(), options["platforms"], bus, providers)`,
   adding each `BuiltTransport.transport` to the router. `BuiltTransport.priority` is a
   per-transport priority; the router config is per kind today, so either add
   per-transport priority to the router or ignore it.

4. **Providers.** The Aqara factories look up two optional provider hooks by attribute
   (or mapping key): `aqara_lan_password(host) -> str | None` (secret, from the vault)
   and `aqara_cloud() -> AqaraCloudApi | None`. Request: add them to the stack's
   `Providers` when the integrator wires secrets.

5. **Daemon/UI.** `PlatformRegistry.describe()` returns a JSON-safe summary (platforms,
   transports, catalog, load errors) for a future `/api/platforms` endpoint.
