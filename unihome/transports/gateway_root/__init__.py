"""gateway_root transport: rooted Xiaomi/Aqara gateway & router hub access.

Public surface:
  * GatewayRootTransport  - the ``Transport`` implementation (MQTT bridge).
  * RootManager / RootPlan - plan & (gated) enable shell access on a device.
  * TelnetShell / SshShell / ShellRunner - async shell access, injectable.
  * MqttBridge            - parse the gateway's internal mosquitto traffic.

Nothing here touches a real device unless a caller explicitly runs it; see
``RootManager.enable`` for the dry-run / confirm gate. Never called on startup.
"""
from __future__ import annotations

from .mqtt_bridge import GatewayRootConfig, GatewayRootTransport, MqttBridge
from .root import RootManager, RootPlan, RootResult, RootStep
from .shell import ShellResult, ShellRunner, SshShell, TelnetShell

__all__ = [
    "GatewayRootConfig",
    "GatewayRootTransport",
    "MqttBridge",
    "RootManager",
    "RootPlan",
    "RootResult",
    "RootStep",
    "ShellResult",
    "ShellRunner",
    "SshShell",
    "TelnetShell",
]
