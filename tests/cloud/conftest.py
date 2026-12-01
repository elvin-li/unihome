import pytest

from tests.cloud.fakes import FakeBroker, FakeCloud


@pytest.fixture
async def cloud():
    c = await FakeCloud().start()
    yield c
    await c.close()


@pytest.fixture
async def broker():
    b = await FakeBroker().start()
    yield b
    await b.close()
