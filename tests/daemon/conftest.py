import asyncio

import pytest

from unihome.daemon.app import Daemon
from unihome.daemon.config import parse_config
from unihome.daemon.demo import demo_stack_factory

from .fake_broker import FakeBroker


async def until(pred, timeout=3.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        assert asyncio.get_running_loop().time() < end, "condition not reached"
        await asyncio.sleep(0.01)


@pytest.fixture
async def broker():
    b = FakeBroker()
    await b.start()
    yield b
    await b.stop()


def make_config(broker=None, **extra):
    data = {"node_id": "t", "http": {"enabled": False, "port": 0}}
    data["mqtt"] = ({"host": "127.0.0.1", "port": broker.port, "keepalive": 30} if broker
                    else {"enabled": False})
    data.update(extra)
    return parse_config(data, env={})


@pytest.fixture
async def daemon(broker):
    d = Daemon(make_config(broker), stack_factory=demo_stack_factory)
    await d.start()
    await until(lambda: any(t.endswith("/config") for t, _, _ in broker.published))
    yield d
    await d.stop()
