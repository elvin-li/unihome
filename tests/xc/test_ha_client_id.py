"""P0-9 on the HA side: persistent client id in entry options, renewal through the account."""
from __future__ import annotations

import asyncio
import logging

from tests.ha.conftest import MemStore
from tests.xc.test_cert_renewal import pem_valid_for

from custom_components.unihome.core.cloud import CloudAccountManager
from custom_components.unihome.const import CONF_CENTRAL_CLIENT_ID
from unihome.transports.cloud.account import default_central_cn


async def test_client_id_made_once_and_kept(hass, harness):
    entry = await harness.setup()
    cid = entry.options[CONF_CENTRAL_CLIENT_ID]
    assert cid.isdigit() and 0 < int(cid) < 2 ** 64
    assert harness.account.client_id == cid
    assert hass.config_entries.reloads == 0          # writing it did not reload the entry
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.options[CONF_CENTRAL_CLIENT_ID] == cid and harness.account.client_id == cid


class FakeApi:
    style = "oauth"

    def __init__(self):
        self.csrs = []

    def account_uid(self):
        return "4242"

    async def central_cert(self, csr_pem):
        from cryptography import x509
        self.csrs.append(x509.load_pem_x509_csr(csr_pem))
        return pem_valid_for(30 * 86400)


def manager(mem, client_id="9000001"):
    return CloudAccountManager(object(), store_factory=lambda k: MemStore(mem, k), restore=None,
                               client_id=client_id)


async def test_bundle_client_id_is_install_id_not_cn():
    mem = {}
    m = manager(mem)
    m.data = {"user_id": "4242", "central": {"cn": "mips.4242.abc.2", "cert_pem": pem_valid_for(9 * 86400),
                                              "key_pem": "k", "ca_pem": "ca", "client_id": "9000001"}}
    assert m.central_cert().client_id == "9000001"
    m.data["central"].pop("client_id")               # stored before R4
    assert m.central_cert().client_id == "9000001"
    m.data["central"].pop("ca_pem")
    assert m.central_cert().ca_pem == b""
    assert m.summary()["central_cert_expires"] > 0


async def test_renewal_issues_cert_for_the_install_id(caplog):
    caplog.set_level(logging.DEBUG)
    mem = {}
    m = manager(mem)
    m.api = FakeApi()
    m.data = {"user_id": "4242", "central": {"cn": "old", "cert_pem": pem_valid_for(3600), "key_pem": "k",
                                              "ca_pem": "the-ca", "client_id": "9000001"}}
    poked = []
    m.cert_listeners.append(lambda: poked.append(1))
    m.start_cert_renewal()
    try:
        for _ in range(200):
            if poked:
                break
            await asyncio.sleep(0.01)
    finally:
        await m.async_close()
    assert poked == [1]
    c = m.data["central"]
    assert c["client_id"] == "9000001" and c["ca_pem"] == "the-ca"
    assert c["cn"] == default_central_cn("4242", "9000001")
    cn = m.api.csrs[0].subject.rfc4514_string()
    assert c["cn"] in cn and "O=Mijia Device" in cn and "C=CN" in cn
    assert mem["unihome.cloud_account"]["central"]["cert_pem"] == c["cert_pem"]
    assert m.summary()["central_cert_expires"] > 0
    assert "PRIVATE KEY" not in caplog.text and "BEGIN CERTIFICATE" not in caplog.text


async def test_cert_from_another_install_id_is_renewed():
    m = manager({})
    m.api = FakeApi()
    m.data = {"user_id": "4242", "central": {"cn": "x", "cert_pem": pem_valid_for(20 * 86400), "key_pem": "k",
                                              "ca_pem": "ca", "client_id": "111"}}
    m.start_cert_renewal()
    try:
        for _ in range(200):
            if m.api.csrs:
                break
            await asyncio.sleep(0.01)
    finally:
        await m.async_close()
    assert m.data["central"]["client_id"] == "9000001"


async def test_legacy_login_cannot_renew():
    m = manager({})
    api = FakeApi()
    api.style = "legacy"
    m.api = api
    assert not await m._issue_central("expiry") and api.csrs == []
    assert not m.report_auth_failure()               # renewal not started yet


async def test_auth_failure_reaches_account_through_pinning_provider():
    from unihome.account_providers import PinningCertProvider
    from unihome.transports.central_mips import _SyncCertAdapter

    m = manager({})
    m.api = FakeApi()
    m.data = {"user_id": "4242", "central": {"cn": "x", "cert_pem": pem_valid_for(20 * 86400), "key_pem": "k",
                                              "ca_pem": "ca", "client_id": "9000001"}}
    m.start_cert_renewal()
    try:
        assert PinningCertProvider(m, ca_pem=b"ca").report_auth_failure() is True
        assert _SyncCertAdapter(m).report_auth_failure() is False   # cooldown
        for _ in range(200):
            if m.api.csrs:
                break
            await asyncio.sleep(0.01)
        assert m.api.csrs
    finally:
        await m.async_close()
