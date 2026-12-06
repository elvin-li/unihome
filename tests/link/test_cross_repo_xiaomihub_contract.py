"""Cross-repo Wave 5 contract, failover, and codec fuzz tests (xiaomihub <-> unihome)."""
from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st

from tests.helpers import poll_until
from tests.xhub.fakes import FakeBroker, FakeHub
from unihome.core.bus import AVAILABILITY, EVENT, PROP, EventBus
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind
from unihome.router import BreakerState, RouterConfig, TransportRouter
from unihome.transports.base import NotSupported, Transport
from unihome.transports.xiaomihub import XhubConfig
from unihome.transports.xiaomihub.link import LinkConfig, LinkedXiaomiHubTransport, codec as C

_DEFAULT_XIAOMIHUB_LIB = Path(__file__).resolve().parents[3] / "xiaomihub" / "lib"
XIAOMIHUB_LIB = Path(os.environ.get("XIAOMIHUB_LIB", str(_DEFAULT_XIAOMIHUB_LIB)))

XCFG = dict(
    probe_window_s=0.3,
    rediscover_min_s=0.05,
    rediscover_max_s=0.2,
    discovery_settle_s=0.05,
    probe_connect_timeout_s=0.5,
    http_timeout_s=0.5,
    http_refresh_s=3600.0,
    http_ports=(1,),
)
LFAST = dict(
    connect_timeout_s=0.5,
    request_timeout_s=1.0,
    keepalive_s=5.0,
    first_wait_s=1.0,
    failover_grace_s=0.6,
    reconnect_min_s=0.05,
    reconnect_max_s=0.2,
)


def _load_xiaomihub_link():
    if not (XIAOMIHUB_LIB / "unihome_link.py").is_file():
        return None
    import sys

    if str(XIAOMIHUB_LIB) not in sys.path:
        sys.path.insert(0, str(XIAOMIHUB_LIB))
    spec = importlib.util.spec_from_file_location("_xh_unihome_link_e2e", XIAOMIHUB_LIB / "unihome_link.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_xh_unihome_link_e2e"] = mod
    spec.loader.exec_module(mod)
    return mod


# ---- Hypothesis wire codec fuzz & parity (always runs) ------------------

_SCALAR_ST = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(1 << 62), max_value=(1 << 62) - 1),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(max_size=40),
    st.binary(max_size=40),
)
_VALUE_ST = st.recursive(
    _SCALAR_ST,
    lambda children: st.one_of(
        st.lists(children, max_size=6),
        st.dictionaries(st.text(max_size=12), children, max_size=6),
    ),
    max_leaves=20,
)


@given(
    items=st.lists(
        st.tuples(
            st.sampled_from([C.PROPS, C.EVENT, C.AVAIL, C.DEVICES, C.GET, C.SET, C.ACTION, C.RESULT]),
            st.integers(min_value=0, max_value=100_000),
            _VALUE_ST,
        ),
        min_size=1,
        max_size=16,
    ),
    split=st.integers(min_value=1, max_value=19),
)
@settings(max_examples=80, deadline=None)
def test_codec_batch_and_chunked_feed_roundtrip(items, split: int) -> None:
    wire = b"".join(C.encode_frame(ft, seq, body) for ft, seq, body in items)
    dec = C.FrameDecoder()
    got: list[tuple[int, int, Any]] = []
    for i in range(0, len(wire), split):
        got.extend(dec.feed(wire[i:i + split]))
    assert len(got) == len(items)
    for (ft_e, seq_e, body_e), (ft_g, seq_g, body_g) in zip(items, got):
        assert (ft_g, seq_g) == (ft_e, seq_e)
        assert body_g == body_e


# ---- Live cross-repo E2E contract & failover tests ---------------------

@pytest.mark.skipif(not (XIAOMIHUB_LIB / "unihome_link.py").is_file(), reason="adjacent xiaomihub repo absent")
@pytest.mark.asyncio
async def test_live_xiaomihub_server_contract_secondary_failover_and_mqtt_switchover(
    sockdir, monkeypatch
) -> None:
    monkeypatch.setenv("XH_OFFLINE", "0")
    monkeypatch.setenv("XH_UNIHOME_LINK_OFFLINE", "0")
    xl = _load_xiaomihub_link()
    assert xl is not None

    sock_path = f"{sockdir}/xh-e2e.sock"
    handled_cmds: list[dict[str, Any]] = []
    srv = xl.UniHomeLinkServer({
        "enabled": True,
        "host": "127.0.0.1",
        "tcp_port": 0,
        "socket_path": sock_path,
        "key": "e2e-shared-key",
        "require_auth_on_unix": False,
        "server_name": "xiaomihub-e2e",
        "devinfo_db": None,
    })
    assert srv.start(wait_s=2.0) is True
    try:
        srv.register_mesh_device(did="5001", pdid=2038, rssi=-58)
        srv.set_mesh_command_handler(lambda cmd: (handled_cmds.append(cmd), True)[1])

        bus = EventBus()
        props_seen: list[PropValue] = []
        events_seen: list[Any] = []
        avail_seen: list[Any] = []
        bus.subscribe(PROP, props_seen.append)
        bus.subscribe(EVENT, events_seen.append)
        bus.subscribe(AVAILABILITY, avail_seen.append)

        broker = await FakeBroker().start()
        hub = FakeHub(broker)
        hub.availability(True)
        hub.add_mesh_switch("5001")

        # Fallback mock CENTRAL_MIPS to verify Router failover on Secondary -4003
        mips_writes: list[PropValue] = []
        mips_actions: list[ActionCall] = []

        class _FakeCentralMips(Transport):
            kind = TransportKind.CENTRAL_MIPS
            priority = 30
            supports_push = True

            def __init__(self, event_bus: EventBus) -> None:
                super().__init__(event_bus)

            async def start(self) -> None:
                pass

            async def stop(self) -> None:
                pass

            def can_reach(self, did: str) -> bool:
                return did == "5001"

            async def list_devices(self):
                return []

            async def get_props(self, keys):
                return [PropValue(key=k, value=None, code=-4001, source=self.kind) for k in keys]

            async def set_props(self, vals):
                mips_writes.extend(vals)
                return [PropValue(key=v.key, value=v.value, code=0, source=self.kind) for v in vals]

            async def call_action(self, call: ActionCall):
                mips_actions.append(call)
                return {"siid": call.siid, "aiid": call.aiid, "out": ["ok"]}

        t = LinkedXiaomiHubTransport(
            bus,
            XhubConfig(mqtt_ports=(broker.port,), confirm_timeout_s=0.5, **XCFG),
            LinkConfig(socket_paths=(sock_path,), tcp_port=srv.bound_tcp_port, key="e2e-shared-key", **LFAST),
        )
        router = TransportRouter(
            [t, _FakeCentralMips(bus)],
            bus,
            config=RouterConfig(hedge_reads=False),
        )
        await router.start()
        try:
            assert await poll_until(lambda: t.channel == "link-unix" and t.can_reach("5001"), timeout=3.0)

            # 1. Push props + event with args from real UniHomeLinkServer -> UniHome bus
            srv.publish_mesh_props(
                did="5001",
                pdid=2038,
                rssi=-55,
                props=[{"siid": 2, "piid": 1, "value": True}],
                events=[{"siid": 3, "eiid": 1, "arguments": [{"piid": 1, "value": 7}]}],
            )
            assert await poll_until(
                lambda: any(p.key == PropKey("5001", 2, 1) and p.value is True for p in props_seen),
                timeout=2.0,
            )
            assert any(e.did == "5001" and e.siid == 3 and e.eiid == 1 for e in events_seen)

            # 2. SET succeeds directly via link when Primary (writable=True)
            res_ok = await router.set_props([PropValue(PropKey("5001", 2, 1), False)])
            assert res_ok[0].code == 0 and res_ok[0].source is TransportKind.XIAOMIHUB
            assert handled_cmds and handled_cmds[-1]["method"] == "set_properties"
            assert handled_cmds[-1]["params"][0]["did"] == "5001"

            # 3. Demote xiaomihub to Secondary (writable=False) -> -4003 -> NotSupported -> CENTRAL_MIPS failover
            srv.set_mesh_writable(False)
            assert await poll_until(lambda: not t._devs["5001"].extra.get("writable", True), timeout=2.0)

            with pytest.raises(NotSupported):
                await t.call_action(ActionCall(did="5001", siid=2, aiid=1, params=()))

            res_failover = await router.set_props([PropValue(PropKey("5001", 2, 1), True)])
            assert res_failover[0].code == 0 and res_failover[0].source is TransportKind.CENTRAL_MIPS
            assert mips_writes and mips_writes[-1].key == PropKey("5001", 2, 1)

            act_out = await router.call_action(ActionCall(did="5001", siid=2, aiid=1, params=(1,)))
            assert act_out["out"] == ["ok"] and mips_actions
            # Circuit breaker on XIAOMIHUB must remain CLOSED (NotSupported is not a failure)
            assert router._breaker(t, "5001").state is BreakerState.CLOSED

            # 4. Link -> MQTT switchover without offline availability bounce
            avail_seen.clear()
            srv.stop()
            assert await poll_until(lambda: t.channel == "mqtt", timeout=3.0)
            await asyncio.sleep(0.7)  # past failover_grace_s
            assert not [a for a in avail_seen if a[0] == "5001" and a[1] is False]
        finally:
            await router.stop()
            await broker.stop()
    finally:
        srv.stop()
