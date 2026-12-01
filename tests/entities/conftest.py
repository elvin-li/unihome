import pytest

from tests.core.conftest import load_spec


@pytest.fixture
def fixture_spec():
    return load_spec
