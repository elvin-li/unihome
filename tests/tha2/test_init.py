"""Entry setup / unload error paths of the integration ``__init__``."""
from __future__ import annotations

import logging

import pytest

import custom_components.unihome as integ
from custom_components.unihome.core import stack_adapter as sa
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryNotReady
from tests.ha.conftest import DOMAIN, light_info
from unihome.core.types import TransportKind


def new_entry(options=None) -> ConfigEntry:
    return ConfigEntry(DOMAIN, data={"mode": "local"}, options={"poll_interval": 0, **(options or {})},
                       title="UniHome", unique_id=DOMAIN)


async def setup_raw(hass, harness, entry=None, **inject):
    """Install the harness, apply extra injections, then run ``async_setup_entry`` directly."""
    harness.install()
    hass.data[DOMAIN].update(inject)
    entry = entry or new_entry()
    hass.config_entries.entries[entry.entry_id] = entry
    return entry, await integ.async_setup_entry(hass, entry)


# ---------------------------------------------------------------- not ready

async def test_core_missing_is_not_ready(hass, harness, monkeypatch):
    def boom():
        raise sa.StackUnavailable("no unihome")

    monkeypatch.setattr(sa, "default_stack_factory", boom)
    with pytest.raises(ConfigEntryNotReady, match="core not installed"):
        await setup_raw(hass, harness)


@pytest.mark.parametrize(("exc", "msg"), [
    (RuntimeError("builder broke"), "builder broke"),          # -> StackUnavailable
    (ValueError("bad router option"), "settings are invalid"),
])
async def test_build_failures_are_not_ready(hass, harness, exc, msg):
    def factory(*a, **kw):
        raise exc

    with pytest.raises(ConfigEntryNotReady, match=msg):
        await setup_raw(hass, harness, stack_factory=factory)


async def test_stack_start_failure_stops_runtime(hass, harness, monkeypatch):
    from custom_components.unihome.runtime import UniHomeRuntime

    real = sa.default_stack_factory()
    stopped = []
    orig_stop = UniHomeRuntime.async_stop

    async def stop(self):
        stopped.append(self)
        await orig_stop(self)

    monkeypatch.setattr(UniHomeRuntime, "async_stop", stop)

    async def factory(*a, **kw):
        stack = await sa.maybe_await(real(*a, **kw))

        def start():
            raise OSError("port in use")

        stack.start = start
        return stack

    with pytest.raises(ConfigEntryNotReady, match="failed to start: OSError"):
        await setup_raw(hass, harness, stack_factory=factory)
    assert len(stopped) == 1


# ---------------------------------------------------------------- tolerated failures

async def test_migration_failure_is_logged_not_fatal(hass, harness, monkeypatch, caplog):
    import custom_components.unihome.migration.legacy as migrate

    async def broken(hass, entry):
        raise KeyError("registry")

    monkeypatch.setattr(migrate, "async_migrate_unique_ids", broken)
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    with caplog.at_level(logging.ERROR):
        entry, ok = await setup_raw(hass, harness)
    assert ok and "migration failed" in caplog.text
    await integ.async_unload_entry(hass, entry)


async def test_account_with_client_id_and_no_cert_renewal(hass, harness):
    made = []

    def factory(hass_, entry_):
        from custom_components.unihome.core.cloud import CloudAccountManager
        from tests.ha.conftest import MemStore

        acc = CloudAccountManager(hass_, store_factory=lambda k: MemStore({}, k), client_id="kept")
        acc.start_cert_renewal = None         # an account without cert renewal
        made.append(acc)
        return acc

    entry, ok = await setup_raw(hass, harness, account_factory=factory)
    assert ok
    assert made[0].client_id == "kept"        # not overwritten from the entry
    assert made[0].cert_listeners == []
    await integ.async_unload_entry(hass, entry)


# ---------------------------------------------------------------- defaults (no injection)

async def test_default_account_factory(hass):
    entry = new_entry({"central_client_id": "cid-1", "ble_bindkeys": {"aa": "00" * 16}})
    acc = integ._account(hass, entry)
    assert acc.client_id == "cid-1"
    assert acc._manual_bindkeys() == {"aa": "00" * 16}
    assert acc._fetch_qr is not None


async def test_default_spec_loader_runs_in_executor(hass, monkeypatch):
    calls = []

    async def executor(fn, *args):
        calls.append(fn)
        return fn(*args)

    hass.async_add_executor_job = executor
    seen = {}

    def loader(session, cache_dir, patch_file):
        seen.update(session=session, cache=cache_dir, patch=patch_file)
        return "LOADER"

    monkeypatch.setattr(sa, "default_spec_loader", loader)
    assert await integ._spec_loader(hass) == "LOADER"
    assert calls == [loader]
    assert seen["cache"].endswith("unihome_spec") and seen["patch"].endswith("unihome_spec_patches.json")


def test_poke_central():
    poked = []

    class Central:
        def notify_cert_changed(self):
            poked.append(1)

    class Plain:
        notify_cert_changed = None

    stack = type("S", (), {"transports": [Central(), Plain(), object()]})()
    integ._poke_central(stack)
    integ._poke_central(object())             # a stack without transports
    assert poked == [1]


async def test_cert_listener_pokes_central(hass, harness):
    entry, ok = await setup_raw(hass, harness)
    acc = entry.runtime_data.account
    assert len(acc.cert_listeners) == 1
    acc.cert_listeners[0]()                   # fake transports have no hook: no error
    await integ.async_unload_entry(hass, entry)


# ---------------------------------------------------------------- unload

async def test_unload_without_runtime_and_failed_platform_unload(hass, harness, monkeypatch):
    entry = new_entry()
    entry.runtime_data = None
    unregistered = []
    import custom_components.unihome.panel as panel

    monkeypatch.setattr(panel, "async_unregister_panel", lambda h: unregistered.append(h))

    async def unload_platforms(entry_, platforms):
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload_platforms)
    assert await integ.async_unload_entry(hass, entry) is False
    assert unregistered == []

    async def unload_ok(entry_, platforms):
        return True

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload_ok)
    assert await integ.async_unload_entry(hass, entry) is True
    assert unregistered == [hass]
