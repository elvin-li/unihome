"""System health page entries: cloud, paths up, devices online."""
from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, callback

from .runtime import integration_version
from .ws.common import _runtime


@callback
def async_register(hass: HomeAssistant, register: Any) -> None:
    register.async_register_info(system_health_info)


async def system_health_info(hass: HomeAssistant) -> dict[str, Any]:
    rt = _runtime(hass)
    if rt is None:
        return {"loaded": False}
    counts = rt.counts()
    rows = [r for r in rt.transport_rows() if r.get("built")]
    up = [r["name"] for r in rows if r.get("connected")]
    acc = rt.account
    summ = acc.summary() if acc is not None and hasattr(acc, "summary") else {}
    if not summ.get("logged_in"):
        cloud = "not signed in"
    elif summ.get("needs_reauth"):
        cloud = "login expired"
    else:
        cloud_rows = [r for r in rows if r["kind"] in ("cloud_http", "cloud_mqtt")]
        cloud = "ok" if any(r.get("connected") for r in cloud_rows) or not cloud_rows else "unreachable"
    return {
        "version": integration_version(),
        "cloud": cloud,
        "paths_up": f"{len(up)}/{len(rows)}",
        "paths": ", ".join(up) or "none",
        "devices_online": f"{counts['online']}/{counts['devices']}",
        "entities": counts["entities"],
    }
