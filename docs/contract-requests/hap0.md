# Contract requests from lane `hap0` (R2)

1. **Router pin by path name (lane fix).** The HA side calls
   `TransportRouter.pin(did, kind | None)` with the `TransportKind` of the path the user
   picked, as the R2 brief says. When two transports share a kind (`xiaomihub` and
   `xiaomihub#2`), a kind cannot say which one is meant. Please also accept the path name
   (`Router.name_of`) as the second argument, and report `pinned` in `snapshot()[did]` as that
   path name (or `None`). Until then `unihome/devices` falls back to the pin stored in the entry
   options. Code: `custom_components/unihome/runtime.py` (`_router_pin`, `device_payload`).

2. **OAuth login redirect (lane cloud / wire).** The panel offers OAuth only when the login
   manager lists `"oauth"` in `methods`. The default manager built in
   `custom_components/unihome/cloud.py` has no `make_oauth`, because the OAuth client id and
   redirect URL are not configured anywhere. To finish OAuth inside HA we need: where the
   client id comes from, and the redirect URL to register. With those, lane hap0 adds an HA view
   that calls `LoginManager.find_oauth_flow(state)` and `submit_oauth_code(...)`.

3. **`Hub.entities` options (lane fix, optional).** The entity manager needs
   `build_entities(..., hide_non_standard=False)` when the user turns that setting off, so it
   calls `unihome.core.entities.build_entities` itself instead of `Hub.entities`. A keyword on
   `Hub.entities(did, **build_kw)` that it forwards would remove that duplication.
