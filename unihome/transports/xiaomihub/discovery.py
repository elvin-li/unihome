"""Find the local xiaomihub without configuration.

Read-only and passive: HTTP GETs against the hub's panel and MQTT *subscribes*
on candidate brokers. Nothing is advertised, nothing is claimed.

Order (first hit wins, later steps only run when earlier ones fail):

1. hub HTTP panel on loopback (``127.0.0.1:18088``): ``/api/ha-bridge`` tells us
   the broker the hub publishes to, plus its topic/discovery prefixes;
2. same on the optional ``host`` hint;
3. MQTT candidates: the broker the hub reported, then loopback ports
   (1883, 18883), then ``host`` on the same ports.
"""
from __future__ import annotations

from dataclasses import dataclass

from unihome.transports._common import is_loopback_host, is_valid_port

from .config import XhubConfig

LOOPBACK = "127.0.0.1"


@dataclass(frozen=True, slots=True)
class Candidate:
    host: str
    port: int
    tls: bool = False
    topic_prefix: str = "xiaomihub"
    discovery_prefix: str = "homeassistant"
    trusted: bool = False       # legacy flag; HTTP-reported candidates are never trusted
    from_http: bool = False     # learned solely from unauthenticated HTTP /api/ha-bridge

    @property
    def loopback(self) -> bool:
        return is_loopback_host(self.host)

    @property
    def label(self) -> str:
        return f"{self.host}:{self.port}"


def http_bases(cfg: XhubConfig) -> list[str]:
    hosts = [LOOPBACK] + ([cfg.host] if cfg.host and cfg.host != LOOPBACK else [])
    return [
        f"http://[{h.strip('[]')}]:{p}" if ":" in h else f"http://{h}:{p}"
        for h in hosts
        for p in cfg.http_ports
    ]


def reported_candidate(cfg: XhubConfig, bridge: dict) -> Candidate | None:
    """Candidate from the hub's own ``/api/ha-bridge`` answer (None if bridge off or downgraded)."""
    host, port = bridge.get("host"), bridge.get("port")
    if not (bridge.get("enabled") and isinstance(host, str) and host and is_valid_port(port)):
        return None
    tls = bool(bridge.get("tls"))
    if cfg.tls and not tls:
        return None
    tp, dp = bridge.get("topic_prefix"), bridge.get("discovery_prefix")
    return Candidate(host, port, tls,
                     tp if isinstance(tp, str) and tp else cfg.topic_prefix,
                     dp if isinstance(dp, str) and dp else cfg.discovery_prefix,
                     trusted=False, from_http=True)


def build_candidates(cfg: XhubConfig, bridge: dict | None, last_good: Candidate | None) -> list[Candidate]:
    out: list[Candidate] = []
    seen: set[tuple[str, int]] = set()

    def add(c: Candidate | None) -> None:
        if c is not None:
            key = (c.host, c.port)
            if key not in seen:
                seen.add(key)
                out.append(c)

    add(last_good)
    if bridge:
        add(reported_candidate(cfg, bridge))
    for port in cfg.mqtt_ports:
        add(Candidate(LOOPBACK, port, False, cfg.topic_prefix, cfg.discovery_prefix))
    if cfg.host:
        for port in cfg.mqtt_ports:
            add(Candidate(cfg.host, port, cfg.tls, cfg.topic_prefix, cfg.discovery_prefix))
    return out
