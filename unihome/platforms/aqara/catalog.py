"""Aqara device catalog: hubs and the classic lumi Zigbee sub-devices.

``verified=False`` means the model id or mapping has not yet been checked against a
captured fixture from real hardware. Model ids come from public sources (vendor
model labels, the XiaomiGateway3 supported-hardware list); treat unverified ones as
best effort and confirm them before relying on them. A hub's ``transports`` says
what is *expected* to work; the user can still configure any transport by hand.

Transport names (see :mod:`unihome.platforms.aqara`):

* ``rooted`` - in-hub mosquitto after the hub was rooted (XG3 style). Fastest.
* ``lan``    - the lumi LAN protocol (UDP 9898, AES key), on hubs that offer it.
* ``cloud``  - Aqara cloud fallback (stub interface in this release).
"""
from __future__ import annotations

from unihome.platforms.base import DeviceCatalog, DeviceModel

VENDOR = "Aqara"

HUBS: tuple[DeviceModel, ...] = (
    DeviceModel(
        model="lumi.gateway.aqcn02", name="Aqara Hub E1", vendor=VENDOR, role="hub",
        family="E1", protocol="zigbee", transports=("rooted", "cloud"),
        converter="lumi_zigbee",
        notes="Rootable (telnet), runs an internal mosquitto; XG3 supports it.",
        extra={"root": "telnet", "mqtt": True},
    ),
    DeviceModel(
        model="lumi.camera.gwagl02", name="Aqara Camera Hub G3 (CN)", vendor=VENDOR, role="hub",
        family="G3", protocol="zigbee", transports=("rooted", "cloud"),
        converter="lumi_zigbee", aliases=("lumi.camera.gwpagl01",),
        notes="gwpagl01 is the global variant. Rootable; internal mosquitto.",
        extra={"root": "telnet", "mqtt": True, "camera": True, "homekit": True},
    ),
    DeviceModel(
        model="lumi.gateway.acn01", name="Aqara Hub M1S", vendor=VENDOR, role="hub",
        family="M1S", protocol="zigbee", transports=("rooted", "cloud"),
        converter="lumi_zigbee", aliases=("lumi.gateway.aeu01",),
        notes="Rootable (telnet) on supported firmware; internal mosquitto.",
        extra={"root": "telnet", "mqtt": True},
    ),
    DeviceModel(
        model="lumi.gateway.iragl5", name="Aqara Hub M2", vendor=VENDOR, role="hub",
        family="M2", protocol="zigbee", transports=("rooted", "cloud"),
        converter="lumi_zigbee", aliases=("lumi.gateway.iragl7", "lumi.gateway.iragl8"),
        notes="Model ids unconfirmed. Rootable on supported firmware; internal mosquitto.",
        extra={"root": "telnet", "mqtt": True},
    ),
    DeviceModel(
        model="lumi.gateway.acn012", name="Aqara Hub M3", vendor=VENDOR, role="hub",
        family="M3", protocol="thread", transports=("rooted", "cloud"),
        converter="lumi_zigbee", aliases=("lumi.gateway.agl004",),
        notes="Model ids unconfirmed. Matter/Thread bridge; rootable on supported firmware.",
        extra={"root": "telnet", "mqtt": True},
    ),
    DeviceModel(
        model="lumi.camera.gwag03", name="Aqara Camera Hub G2H", vendor=VENDOR, role="hub",
        family="G2H", protocol="zigbee", transports=("rooted", "cloud"),
        converter="lumi_zigbee", aliases=("lumi.camera.gwagl01",),
        notes="HomeKit / HKSV camera hub with Zigbee 3.0; rootable (telnet); no native RTSP/ONVIF; pair via HomeKit Device + go2rtc >= 1.9.15.",
        extra={"root": "telnet", "mqtt": True, "camera": True, "homekit": True, "hksv": True, "go2rtc_min": "1.9.15"},
    ),
    DeviceModel(
        model="lumi.camera.agl001", name="Aqara Camera Hub G2H Pro", vendor=VENDOR, role="hub",
        family="G2H", protocol="zigbee", transports=("rooted", "cloud"),
        converter="lumi_zigbee", aliases=("lumi.camera.gwpagl02",),
        notes="HomeKit / HKSV camera hub with Zigbee 3.0 & microSD/Samba NAS recording; rootable (telnet); no native RTSP/ONVIF; pair via HomeKit Device + go2rtc >= 1.9.15.",
        extra={"root": "telnet", "mqtt": True, "camera": True, "homekit": True, "hksv": True, "nas_recording": True, "go2rtc_min": "1.9.15"},
    ),
    DeviceModel(
        model="lumi.aircondition.acn05", name="Aqara Air Conditioning Companion P3", vendor=VENDOR, role="hub",
        family="P3", protocol="zigbee", transports=("rooted", "cloud"),
        converter="lumi_zigbee",
        notes="Zigbee 3.0 gateway and IR AC companion; rootable (telnet); internal mosquitto.",
        extra={"root": "telnet", "mqtt": True, "homekit": True},
    ),
    DeviceModel(
        model="lumi.gateway.aqhm01", name="Aqara Hub (HomeKit)", vendor=VENDOR, role="hub",
        family="Hub", protocol="zigbee", transports=("lan", "cloud"),
        converter="lumi_lan", aliases=("lumi.gateway.aqhm02",),
        notes="LAN protocol only after the user turns on developer (LAN) mode.",
    ),
    DeviceModel(
        model="lumi.gateway.v3", name="Mi Smart Gateway 2", vendor="Xiaomi", role="hub",
        family="Gateway2", protocol="zigbee", transports=("lan", "cloud"),
        converter="lumi_lan", aliases=("lumi.acpartner.v3",),
        notes="Classic lumi LAN protocol hub. acpartner.v3 is the AC partner.",
    ),
)

# Sub-devices: ``extra["lan_model"]`` is the short name the LAN protocol reports.
DEVICES: tuple[DeviceModel, ...] = (
    DeviceModel(model="lumi.sensor_magnet", name="Door/window sensor", vendor="Xiaomi",
                protocol="zigbee", transports=("rooted", "lan", "cloud"), converter="lumi_lan",
                extra={"lan_model": "magnet"}),
    DeviceModel(model="lumi.sensor_magnet.aq2", name="Aqara door/window sensor", vendor=VENDOR,
                protocol="zigbee", transports=("rooted", "lan", "cloud"), converter="lumi_lan",
                extra={"lan_model": "sensor_magnet.aq2"}),
    DeviceModel(model="lumi.sensor_motion", name="Motion sensor", vendor="Xiaomi",
                protocol="zigbee", transports=("rooted", "lan", "cloud"), converter="lumi_lan",
                extra={"lan_model": "motion"}),
    DeviceModel(model="lumi.sensor_motion.aq2", name="Aqara motion sensor", vendor=VENDOR,
                protocol="zigbee", transports=("rooted", "lan", "cloud"), converter="lumi_lan",
                extra={"lan_model": "sensor_motion.aq2"}),
    DeviceModel(model="lumi.sensor_ht", name="Temperature/humidity sensor", vendor="Xiaomi",
                protocol="zigbee", transports=("rooted", "lan", "cloud"), converter="lumi_lan",
                extra={"lan_model": "sensor_ht"}),
    DeviceModel(model="lumi.weather", name="Aqara temperature/humidity/pressure sensor",
                vendor=VENDOR, protocol="zigbee", transports=("rooted", "lan", "cloud"),
                converter="lumi_lan", extra={"lan_model": "weather.v1"}),
    DeviceModel(model="lumi.plug", name="Smart plug (Zigbee)", vendor="Xiaomi",
                protocol="zigbee", transports=("rooted", "lan", "cloud"), converter="lumi_lan",
                extra={"lan_model": "plug"}),
    DeviceModel(model="lumi.sensor_switch", name="Wireless switch", vendor="Xiaomi",
                protocol="zigbee", transports=("rooted", "lan", "cloud"), converter="lumi_lan",
                extra={"lan_model": "switch"}),
)


def build_catalog() -> DeviceCatalog:
    return DeviceCatalog((*HUBS, *DEVICES))


def lan_model_index(catalog: DeviceCatalog) -> dict[str, str]:
    """LAN short model name -> full model id."""
    out: dict[str, str] = {}
    for m in catalog:
        short = m.extra.get("lan_model")
        if isinstance(short, str):
            out[short] = m.model
    return out
