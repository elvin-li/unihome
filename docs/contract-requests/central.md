# Contract requests from lane `central`

1. `TransportHealth` has no field for "why not connected". Zero-config needs the panel to
   show e.g. "waiting for cloud login" vs "no central hub found". Meanwhile
   `CentralMipsTransport.state` is one of `idle | waiting_certs | no_hub | connecting |
   connected | disabled`, and `health.last_error` carries a readable reason.
   Request: add `state: str = ""` to `TransportHealth`.

2. Cert hand-off from the cloud lane. The transport's default provider is
   `unihome.transports.central_mips.CertSlot`. The cloud lane's account sync should call
   `transport.cert_provider.set(CertBundle(ca_pem, cert_pem, key_pem, client_id))`
   after login; the link comes up without a restart. Request: the integrator / daemon
   wires this (no import between lanes). Any object with `async get_certs()` raising
   `CertsUnavailable` when empty also works.

3. Config: `CentralMipsConfig.from_dict(d)` accepts the `central_mips` object of
   `/config/unihome.json`; every key is optional (`{}` works).
