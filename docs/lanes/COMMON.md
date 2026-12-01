# Common rules for every UniHome lane

* Work ONLY in your worktree `/Volumes/PhotoVault/ai-offload/unihome-lanes/<lane>` (branch `lane/<lane>`).
* First read `docs/ARCHITECTURE.md`, `unihome/core/types.py`, `unihome/core/bus.py`,
  `unihome/transports/base.py`. They are the binding contract. Do not edit them;
  write `docs/contract-requests/<lane>.md` if you need a change, and work around it meanwhile.
* Python 3.11+, asyncio, stdlib + cryptography + aiohttp only. Use `.venv/bin/python`.
* Tests: `tests/<lane>/` with an empty `__init__.py`; run `.venv/bin/python -m pytest -q tests/<lane>`.
  No network to any real host. Use loopback fakes and fixtures.
* HARD SAFETY: never send a packet to 192.168.1.0/24, the production hub 192.168.1.202,
  the running xiaomihub, or any device. Never run root/telnet/ssh commands against anything.
  Never run launchctl, docker or brew.
* CLEAN-ROOM: XiaoMi/ha_xiaomi_home has a Xiaomi non-commercial, HA-only license.
  Learn protocol facts from it at most; never copy its code, comments or structure.
  AlexxIT/XiaomiGateway3 (MIT) and al-one/hass-xiaomi-miot (Apache-2.0) may be vendored
  in small parts under `third_party/xg3/` or `third_party/miot/` with LICENSE and attribution.
* Our own repos are READ ONLY references: `/Users/a0000/Services/xiaomihub`,
  `/Users/a0000/Services/esphome-xiaomi-mesh`. Do not modify, run or start them.
* Never log tokens, keys or certs. No secrets in fixtures (use obvious fake values).
* Commit small steps on your branch, `git add` only your own paths. Do not push.
  Do not touch other worktrees or `main`.
* Write nothing outside your worktree (scratch under `$KIROCREW_SCRATCH` is fine).
* Stop when your module is complete and its tests pass. Final reply: files added,
  test count and result, commit hashes, contract requests, open questions.
