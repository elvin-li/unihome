"""R9 S2: the central-hub SSH fast-link keeps its host keys in a UniHome-owned file.

With only ``StrictHostKeyChecking=accept-new`` and ssh's default ``~/.ssh/known_hosts``, a
HA container whose home is missing, read-only or reset on update never keeps the learned key,
so every start trusts whatever key the "hub" shows (password or broker traffic to a MITM).
"""
from __future__ import annotations

import os

import pytest

from custom_components.unihome.core import stack_adapter as sa
from unihome.transports.central_mips.ssh_bridge import (
    CentralSshConfig,
    _base_ssh_argv,
    probe_central_ssh,
)


def _opt(argv: list[str], name: str) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "-o" and argv[i + 1].startswith(name + "=")]


def test_argv_pins_known_hosts_file_when_configured(tmp_path):
    kh = str(tmp_path / "my ha" / ".storage" / "kh%h")
    argv = _base_ssh_argv(CentralSshConfig(enabled=True, host="10.0.0.2", known_hosts=kh).validated())
    assert _opt(argv, "UserKnownHostsFile") == [f'UserKnownHostsFile="{kh.replace("%", "%%")}"']
    assert _opt(argv, "StrictHostKeyChecking") == ["StrictHostKeyChecking=accept-new"]


@pytest.mark.parametrize("bad", ["relative/kh", "/a\nb", '/a"b'])
def test_known_hosts_path_is_validated(bad):
    with pytest.raises(ValueError):
        CentralSshConfig(enabled=True, host="10.0.0.2", known_hosts=bad).validated()


def test_to_stack_options_puts_known_hosts_under_config_storage(tmp_path):
    opts = {"central_ssh": {"enabled": True, "host": "10.0.0.2", "password": "fake"}}
    out = sa.to_stack_options(opts, config_dir=str(tmp_path))
    ssh = out["transports"]["central_mips"]["options"]["ssh"]
    assert ssh["known_hosts"] == os.path.join(str(tmp_path), ".storage", sa.CENTRAL_SSH_KNOWN_HOSTS)
    argv = _base_ssh_argv(CentralSshConfig.from_dict(ssh).validated())
    assert _opt(argv, "UserKnownHostsFile")
    assert "known_hosts" not in opts["central_ssh"]          # stored options untouched


async def test_panel_probe_uses_the_same_known_hosts_file(hass, monkeypatch):
    from custom_components.unihome import ws as ws_mod

    seen: list[CentralSshConfig] = []

    async def fake_probe(cfg, **_kw):
        seen.append(cfg)
        return await probe_central_ssh(cfg, runner=_runner)

    async def _runner(argv, env, timeout):
        seen.append(argv)
        return 0, "MODEL=x\nPORTS=127.0.0.1:1883\nSOCAT=0\n", ""

    class _Rt:
        def option(self, key, default=None):
            return {}

    class _Conn:
        def __init__(self):
            self.result = self.error = None

        def send_result(self, _id, res):
            self.result = res

        def send_error(self, _id, code, msg):
            self.error = (code, msg)

    # the handler reads _need_rt from the module it is defined in (ws_gateway since R10)
    import sys

    handler_mod = sys.modules[ws_mod.ws_central_ssh_probe.__module__]
    monkeypatch.setattr(handler_mod, "_need_rt", lambda *_a: _Rt())
    monkeypatch.setattr("unihome.transports.central_mips.ssh_bridge.probe_central_ssh", fake_probe)
    conn = _Conn()
    handler = getattr(ws_mod.ws_central_ssh_probe, "__wrapped__", ws_mod.ws_central_ssh_probe)
    while hasattr(handler, "__wrapped__"):
        handler = handler.__wrapped__
    await handler(hass, conn, {"id": 1, "type": "unihome/central_ssh_probe", "host": "10.0.0.2",
                               "port": 22, "lan_port": 18889, "user": "root", "key_path": "",
                               "password": "fake"})
    assert conn.error is None, conn.error
    want = sa.central_ssh_known_hosts(hass.config.config_dir)
    assert seen and seen[0].known_hosts == want
    assert _opt(seen[1], "UserKnownHostsFile") == [f'UserKnownHostsFile="{want}"']
