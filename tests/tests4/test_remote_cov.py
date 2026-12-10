"""Coverage for custom_components.unihome.remote: IR code store, parsing, LAN/cloud paths."""
from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from homeassistant.exceptions import HomeAssistantError  # noqa: E402

from custom_components.unihome import remote as rm  # noqa: E402
from custom_components.unihome.remote import IrCodeStore, UniHomeRemote  # noqa: E402


class MemStore:
    def __init__(self, data: Any = None) -> None:
        self.data = data
        self.saves = 0

    async def async_load(self) -> Any:
        return self.data

    async def async_save(self, data: Any) -> None:
        self.saves += 1
        self.data = data


async def test_ir_store_roundtrip_and_clamping() -> None:
    mem = MemStore({"d1": {"tv": {"power": {"code": "AA", "freq": 38000}}}})
    store = IrCodeStore(mem)
    assert store.devices_for("d1") == {}                    # not loaded yet
    await store.async_load()
    await store.async_load()                                # second load is a no-op
    assert store.get("d1", "tv", "power")["code"] == "AA" and store.get("d1", "tv", "x") is None
    assert store.get("zz", "tv", "x") is None
    await store.async_put("d1", "tv", "vol", "B" * 5000, freq=-5)
    rec = store.get("d1", "tv", "vol")
    assert len(rec["code"]) == 4096 and rec["freq"] == rm.DEFAULT_IR_FREQ
    assert await store.async_delete("none", "tv", ["a"]) == 0
    assert await store.async_delete("d1", "tv", ["missing"]) == 0
    assert await store.async_delete("d1", "tv", ["power", "vol", "power"]) == 2
    assert "tv" not in store.devices_for("d1") and mem.saves == 2
    fresh = IrCodeStore(MemStore("not a dict"))
    await fresh.async_load()
    assert fresh.devices_for("d1") == {}


def test_extract_learned_code_shapes() -> None:
    f = rm._extract_learned_code
    assert f({"code": " AB ", "freq": "40000"}) == ("AB", 40000)
    assert f({"code": "AB", "freq": "bad"}) == ("AB", rm.DEFAULT_IR_FREQ)
    assert f({"code": "AB", "freq": 0}) == ("AB", rm.DEFAULT_IR_FREQ)
    assert f({"code": "", "result": {"code": "CD"}}) == ("CD", rm.DEFAULT_IR_FREQ)
    assert f({"code": ""}) is None and f({"result": None}) is None
    assert f(["EF"]) == ("EF", rm.DEFAULT_IR_FREQ)
    assert f([{"code": "GH", "freq": 1}]) == ("GH", 1)
    assert f([" "]) is None and f([]) is None and f([1]) is None and f("x") is None and f(None) is None


def test_get_ir_store_reuses_or_wraps(monkeypatch: pytest.MonkeyPatch) -> None:
    hass = SimpleNamespace(data={})
    monkeypatch.setattr("homeassistant.helpers.storage.Store", lambda *a, **k: MemStore(), raising=False)
    first = rm._get_ir_store(hass)
    assert rm._get_ir_store(hass) is first
    raw = SimpleNamespace(data={rm.DOMAIN: {"ir_store": MemStore()}})
    wrapped = rm._get_ir_store(raw)
    assert isinstance(wrapped, IrCodeStore) and raw.data[rm.DOMAIN]["ir_store"] is wrapped


class _Lan:
    def __init__(self, reach: bool = True, results: list[Any] | None = None) -> None:
        self.reach = reach
        self.results = results or []
        self.calls: list[tuple] = []

    def can_reach(self, did: str) -> bool:
        return self.reach

    async def request(self, did: str, method: str, params: Any) -> Any:
        self.calls.append((method, params))
        if not self.results:
            return ["ok"]
        res = self.results.pop(0)
        if isinstance(res, Exception):
            raise res
        return res


def _remote(monkeypatch: pytest.MonkeyPatch, *, transports: list[Any], account: Any = None,
            store: IrCodeStore | None = None) -> UniHomeRemote:
    ent = UniHomeRemote.__new__(UniHomeRemote)
    ent.rt = SimpleNamespace(stack=SimpleNamespace(transports=transports), account=account,
                             available=lambda did: True)
    ent.did = "d1"
    ent._store = store or IrCodeStore(MemStore())
    ent._poll_interval = 0.0
    ent.written = 0
    ent.async_write_ha_state = lambda: setattr(ent, "written", ent.written + 1)  # type: ignore[method-assign]
    return ent


async def test_state_and_noop_services(monkeypatch: pytest.MonkeyPatch) -> None:
    ent = _remote(monkeypatch, transports=[])
    assert ent.is_on is True
    assert ent.extra_state_attributes == {"stored_devices": [], "stored_commands": 0}
    assert await ent.async_turn_on() is None and await ent.async_turn_off() is None


async def test_rpc_paths_lan_cloud_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    lan = _Lan()
    ent = _remote(monkeypatch, transports=[SimpleNamespace(), _Lan(reach=False), lan])
    assert await ent._miio_rpc("m", {"a": 1}) == ("miio_lan", ["ok"])

    # LAN fails -> cloud answers with a plain value, an envelope, or an error
    class Api:
        def __init__(self, reply: Any) -> None:
            self.reply = reply

        async def request(self, path: str, body: dict) -> Any:
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

    def acct(reply: Any) -> Any:
        return SimpleNamespace(cloud=lambda: {"api": Api(reply)})

    bad_lan = _Lan(results=[TimeoutError("down")])
    ent = _remote(monkeypatch, transports=[bad_lan], account=acct({"code": 0, "result": {"code": "X"}}))
    assert await ent._miio_rpc("m", {}) == ("cloud", {"code": "X"})
    ent = _remote(monkeypatch, transports=[], account=acct("plain"))
    assert await ent._miio_rpc("m", {}) == ("cloud", "plain")
    ent = _remote(monkeypatch, transports=[], account=acct({"code": 7}))
    with pytest.raises(HomeAssistantError, match="cloud IR RPC error 7"):
        await ent._miio_rpc("m", {})
    ent = _remote(monkeypatch, transports=[], account=acct(OSError("net")))
    with pytest.raises(HomeAssistantError, match="OSError"):
        await ent._miio_rpc("m", {})
    ent = _remote(monkeypatch, transports=[])
    with pytest.raises(HomeAssistantError, match="no local miio or cloud path"):
        await ent._miio_rpc("m", {})
    ent = _remote(monkeypatch, transports=[], account=SimpleNamespace(cloud=lambda: None))
    with pytest.raises(HomeAssistantError, match="no local miio"):
        await ent._miio_rpc("m", {})


async def test_send_command_validation_repeats_and_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    lan = _Lan()
    ent = _remote(monkeypatch, transports=[lan])
    await ent._store.async_put("d1", "default", "power", "AA", 38000)
    with pytest.raises(HomeAssistantError, match="at least one"):
        await ent.async_send_command([])
    with pytest.raises(HomeAssistantError, match="empty raw"):
        await ent.async_send_command(["raw: "])
    with pytest.raises(HomeAssistantError, match="unknown IR command"):
        await ent.async_send_command(["nope"], device="  ")
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    monkeypatch.setattr(rm, "asyncio", SimpleNamespace(sleep=fake_sleep, Lock=rm.asyncio.Lock))
    await ent.async_send_command("power", num_repeats=2, delay_secs=0.5)
    assert len(lan.calls) == 2 and slept == [0.5]
    await ent.async_send_command(["power", "raw:ZZ"], delay_secs=0.1)
    assert slept == [0.5, 0.1] and len(lan.calls) == 4


async def test_learn_command_polling_timeout_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    ent = _remote(monkeypatch, transports=[_Lan(results=[
        ["ok"], RuntimeError("read glitch"), {"code": ""}, {"code": "CODE1", "freq": 36000},
        ["ok"], {"code": "CODE2"},
    ])])
    with pytest.raises(HomeAssistantError, match="command name is required"):
        await ent.async_learn_command(command=[" "])
    with pytest.raises(HomeAssistantError, match="command name is required"):
        await ent.async_learn_command()
    await ent.async_learn_command(device="tv", command=["a", "b"], timeout=5)
    assert ent._store.get("d1", "tv", "a") == {"code": "CODE1", "freq": 36000}
    assert ent._store.get("d1", "tv", "b")["code"] == "CODE2" and ent.written == 1

    ticks = iter([0.0, 0.0, 10.0, 10.0, 10.0])
    monkeypatch.setattr(rm, "time", SimpleNamespace(monotonic=lambda: next(ticks, 10.0), time=time.time))
    never = _remote(monkeypatch, transports=[_Lan(results=[["ok"], {"code": ""}])])
    with pytest.raises(HomeAssistantError, match="timed out"):
        await never.async_learn_command(command="x", timeout=0.1)


async def test_delete_command_updates_state_and_added_to_hass(monkeypatch: pytest.MonkeyPatch) -> None:
    ent = _remote(monkeypatch, transports=[])
    await ent._store.async_put("d1", "default", "a", "AA")
    await ent.async_delete_command("a")
    await ent.async_delete_command(["", None])
    assert ent.written == 1 and ent.extra_state_attributes["stored_commands"] == 0
    from custom_components.unihome.entity import UniHomeEntity

    async def base(self: Any) -> None:
        return None

    monkeypatch.setattr(UniHomeEntity, "async_added_to_hass", base)
    await ent.async_added_to_hass()
