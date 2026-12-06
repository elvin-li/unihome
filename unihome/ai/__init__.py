"""AI control for UniHome: plain-word commands and rules over the devices the user allowed.

Everything the model sends back is untrusted input. The model only ever sees the devices the
user allowed for AI (:mod:`unihome.ai.catalog`); every reply goes through the strict validator
in :mod:`unihome.ai.plan` before :mod:`unihome.ai.executor` runs anything. Risky devices
(locks, openers, valves, heaters, cooking appliances, alarm panels, cameras) are never run by
AI on its own, and AI never unlocks a lock.

No Home Assistant imports here: the HA glue lives in ``custom_components/unihome/ai/control.py``.
"""
